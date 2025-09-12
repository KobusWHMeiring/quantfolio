import argparse
import pandas as pd
from datetime import datetime, timedelta
import historian

# --- CONFIG ---
INITIAL_CAPITAL = 10000.0

def run_backtest(start_date, end_date, frequency='daily'):
    """
    Runs a stateful, drift-aware backtest using historical run artifacts.
    """
    print("=" * 50 + "\n      INITIALIZING BACKTESTER\n" + "=" * 50)
    print(f"Period: {start_date} to {end_date}\nInitial Capital: ${INITIAL_CAPITAL:,.2f}\nRebalancing Frequency: {frequency.capitalize()}")

    # 1. Get runs from historian
    all_runs = historian.get_runs_in_range(start_date, end_date)
    if not all_runs:
        print("No analysis runs found in the specified date range. Exiting.")
        return

    # --- NEW: Filter runs based on rebalancing frequency ---
    print(f"\nFound {len(all_runs)} total analysis runs. Filtering for '{frequency}' frequency...")
    
    # Convert to DataFrame for easier manipulation
    runs_df = pd.DataFrame(all_runs, columns=['run_id', 'timestamp_str'])
    runs_df['timestamp'] = pd.to_datetime(runs_df['timestamp_str'], format='ISO8601')

    if frequency == 'daily':
        runs_df['period'] = runs_df['timestamp'].dt.date
    elif frequency == 'weekly':
        # Using 'W-MON' to define weeks starting on Monday.
        runs_df['period'] = runs_df['timestamp'].dt.to_period('W-MON').apply(lambda p: p.start_time.date())

    # For each period, find the index of the latest run
    latest_run_indices = runs_df.groupby('period')['timestamp'].idxmax()
    
    # Select only the latest runs and sort chronologically
    filtered_runs_df = runs_df.loc[latest_run_indices].sort_values('timestamp')
    
    # Convert to a list of tuples with the parsed datetime object
    runs = list(zip(filtered_runs_df['run_id'], filtered_runs_df['timestamp']))
    
    if not runs or len(runs) < 2:
        print("Backtest requires at least two rebalancing points in the specified date range after frequency filtering. Exiting.")
        return

    print(f"Found {len(runs)} rebalancing points to process.")

    # 2. Initialize state
    portfolio_units = {}
    total_turnover_usd = 0.0
    asset_stats = {} # {'BTC': {'trades': 0, 'peak_weight': 0.0}}
    portfolio_history = [] # List of portfolio values at each rebalance point

    # 3. Initial Investment (first run)
    first_run_id, first_run_ts = runs[0]
    print(f"\n--- Initializing portfolio on {first_run_ts.date()} (Run: {first_run_id}) ---")

    # Load initial artifacts
    initial_targets_artifact = historian.get_artifacts_for_run(first_run_id, 'final_target_allocations')
    initial_universe_artifacts = historian.get_artifacts_for_run(first_run_id, 'raw_universe_df%')

    if not initial_targets_artifact or not initial_universe_artifacts:
        print(f"ERROR: Missing essential artifacts for initial run {first_run_id}. Cannot start backtest.")
        return

    initial_targets_df = list(initial_targets_artifact.values())[0]
    # Combine all universe DFs and create a price map
    all_universe_df = pd.concat(initial_universe_artifacts.values(), ignore_index=True).drop_duplicates(subset=['symbol'])
    price_map = pd.Series(all_universe_df.current_price.values, index=all_universe_df.symbol).to_dict()

    portfolio_value = INITIAL_CAPITAL
    for _, row in initial_targets_df.iterrows():
        symbol = row['symbol']
        target_usd = row['target_weight'] * portfolio_value
        price = price_map.get(symbol)

        if price and price > 0:
            units = target_usd / price
            portfolio_units[symbol] = units
            print(f"  -> BUY: {units:,.4f} units of {symbol} for ${target_usd:,.2f}")
            # Initialize asset stats
            asset_stats[symbol] = {'trades': 1, 'peak_weight': row['target_weight']}
        else:
            print(f"  -> WARNING: Cannot buy '{symbol}', price not found or is zero in initial run.")
    
    portfolio_history.append(portfolio_value)

    # 4. Simulation Loop
    for i in range(1, len(runs)):
        # --- SETUP for current iteration ---
        current_run_id, current_run_ts = runs[i]
        print(f"\n--- Rebalancing on {current_run_ts.date()} (Run: {current_run_id}) ---")

        # Load artifacts for the current step
        current_universe_artifacts = historian.get_artifacts_for_run(current_run_id, 'raw_universe_df%')
        current_targets_artifact = historian.get_artifacts_for_run(current_run_id, 'final_target_allocations')

        if not current_targets_artifact or not current_universe_artifacts:
            print(f"  -> WARNING: Skipping run {current_run_id} due to missing artifacts.")
            portfolio_history.append(portfolio_history[-1]) # Assume value carries over
            continue
        
        # Create price map for this period
        current_all_universe_df = pd.concat(current_universe_artifacts.values(), ignore_index=True).drop_duplicates(subset=['symbol'])
        current_price_map = pd.Series(current_all_universe_df.current_price.values, index=current_all_universe_df.symbol).to_dict()

        # A. Mark to Market (Drift)
        drifted_portfolio_usd = {}
        new_portfolio_value = 0
        print("  Marking to market (simulating drift)...")
        for symbol, units in portfolio_units.items():
            price = current_price_map.get(symbol)
            if price is not None:
                usd_value = units * price
                drifted_portfolio_usd[symbol] = usd_value
                new_portfolio_value += usd_value
            else:
                print(f"  -> WARNING: Asset '{symbol}' held from previous run not found in current universe. Assuming value is $0.")
                drifted_portfolio_usd[symbol] = 0
        
        print(f"  Drifted Portfolio Value: ${new_portfolio_value:,.2f}")
        portfolio_history.append(new_portfolio_value)

        # B. Determine New Target
        current_targets_df = list(current_targets_artifact.values())[0]
        new_target_usd = {}
        for _, row in current_targets_df.iterrows():
            new_target_usd[row['symbol']] = row['target_weight'] * new_portfolio_value
            # Update peak weight if necessary
            if row['symbol'] in asset_stats:
                asset_stats[row['symbol']]['peak_weight'] = max(asset_stats[row['symbol']]['peak_weight'], row['target_weight'])
            else: # New asset
                asset_stats[row['symbol']] = {'trades': 0, 'peak_weight': row['target_weight']}

        # C. Calculate & Record Trades
        all_symbols_in_play = set(drifted_portfolio_usd.keys()) | set(new_target_usd.keys())
        sells_this_run = 0
        print("  Calculating rebalancing trades...")
        for symbol in sorted(list(all_symbols_in_play)):
            current_val = drifted_portfolio_usd.get(symbol, 0)
            target_val = new_target_usd.get(symbol, 0)
            delta = target_val - current_val

            if abs(delta) > 0.01: # Threshold to ignore dust
                if symbol not in asset_stats: # Should be caught above, but as a safeguard
                    asset_stats[symbol] = {'trades': 0, 'peak_weight': 0}
                asset_stats[symbol]['trades'] += 1
                if delta < 0: # Sell
                    print(f"    - SELL: ${abs(delta):,.2f} of {symbol}")
                    sells_this_run += abs(delta)
                else: # Buy
                    print(f"    - BUY: ${delta:,.2f} of {symbol}")
        
        total_turnover_usd += sells_this_run

        # --- NEW: Calculate and log turnover for this specific period ---
        period_turnover_pct = 0
        if new_portfolio_value > 0:
            period_turnover_pct = (sells_this_run / new_portfolio_value) * 100
        print(f"  Turnover this period: {period_turnover_pct:.2f}% (${sells_this_run:,.2f} of ${new_portfolio_value:,.2f})")

        # D. "Execute" and Update State
        next_portfolio_units = {}
        for symbol, target_usd in new_target_usd.items():
            price = current_price_map.get(symbol)
            if price and price > 0:
                units = target_usd / price
                next_portfolio_units[symbol] = units
            else:
                print(f"  -> WARNING: Cannot execute buy for '{symbol}', price not found or is zero in current run.")
        
        portfolio_units = next_portfolio_units

    # 5. Final Report
    print("\n" + "=" * 50 + "\n      BACKTEST COMPLETE - FINAL REPORT\n" + "=" * 50)
    
    end_value = portfolio_history[-1]
    total_return_pct = ((end_value - INITIAL_CAPITAL) / INITIAL_CAPITAL) * 100
    
    num_days = (current_run_ts - first_run_ts).days
    if num_days == 0: num_days = 1
    
    avg_portfolio_value = sum(portfolio_history) / len(portfolio_history) if portfolio_history else 0
    annualized_turnover_pct = 0
    if avg_portfolio_value > 0:
        annualized_turnover_pct = (total_turnover_usd / avg_portfolio_value) * (365 / num_days) * 100

    print(f"Backtest Period:           {first_run_ts.date()} to {current_run_ts.date()} ({num_days} days)")
    print(f"Starting Portfolio Value:  ${INITIAL_CAPITAL:,.2f}")
    print(f"Ending Portfolio Value:    ${end_value:,.2f}")
    print(f"Total Return:              {total_return_pct:+.2f}%")
    print("-" * 25)
    print(f"Total Turnover (Sells):    ${total_turnover_usd:,.2f}")
    print(f"Annualized Turnover:       {annualized_turnover_pct:.2f}%")

    print("\n--- Asset-Level Statistics ---")
    stats_df = pd.DataFrame.from_dict(asset_stats, orient='index')
    stats_df.index.name = 'Symbol'
    stats_df.rename(columns={'trades': 'Trade Count', 'peak_weight': 'Peak Weight'}, inplace=True)
    print(stats_df.sort_values(by='Trade Count', ascending=False).to_string(formatters={'Peak Weight': '{:.2%}'.format}))
    print("=" * 50)


def main():
    parser = argparse.ArgumentParser(description="A stateful, drift-aware backtesting engine for Quantfolio.")
    parser.add_argument('--start', required=True, help='Start date for the backtest in YYYY-MM-DD format.')
    parser.add_argument('--end', required=True, help='End date for the backtest in YYYY-MM-DD format.')
    parser.add_argument(
        '--frequency',
        default='daily',
        choices=['daily', 'weekly'],
        help='Rebalancing frequency (daily or weekly). Default is daily.'
    )
    args = parser.parse_args()
    
    run_backtest(args.start, args.end, args.frequency)

if __name__ == "__main__":
    main()