# trader.py

import sqlite3
import ccxt
import pandas as pd
import pprint
import time
import uuid # Import uuid for unique run IDs

from datetime import datetime, timezone
import json
from pathlib import Path

import config

import historian # NEW: Import our new historian module
import argparse

# --- NEW: Define path for run artifacts ---
ARTIFACTS_DIR = Path("run_artifacts")
TARGET_ALLOCATIONS_FILE = ARTIFACTS_DIR / "target_allocations.json"
DB_FILE = "quantfolio_history.db"

# --- CORE SETTINGS ---
PORTFOLIO_USD_VALUE = 2100.0
DRY_RUN = False # Set to True for safety during testing

def _get_previous_allocations():
    """
    Helper to get the full allocation plan from the most recent run from the historian DB.
    Returns a DataFrame with symbol, basket_name, target_weight.
    """
    conn = sqlite3.connect(DB_FILE)
    df = pd.DataFrame()
    try:
        cursor = conn.cursor()
        # Find the most recent run_id from the target_allocations table
        cursor.execute("SELECT run_id FROM target_allocations ORDER BY timestamp DESC LIMIT 1")
        result = cursor.fetchone()
        
        if result:
            latest_run_id = result[0]
            query = "SELECT symbol, basket_name, target_weight FROM target_allocations WHERE run_id = ?"
            df = pd.read_sql_query(query, conn, params=(latest_run_id,))
    except sqlite3.Error as e:
        print(f"  -> DATABASE WARNING: Could not read previous allocations: {e}")
    finally:
        conn.close()
    return df


def log_final_snapshot(exchange, run_id):
    """Fetches the latest balances and logs a final portfolio snapshot."""
    try:
        print("Fetching final balances for end-of-run snapshot...")
        final_run_id = f"{run_id}_final"
        
        # Fetch up-to-date balances
        balance = exchange.fetch_balance()
        current_balances = { asset: amount for asset, amount in balance['total'].items() if amount > 0 }

        # Get the latest prices to calculate USD value
        all_symbols_in_play = list(current_balances.keys())
        markets_to_fetch = [f"{symbol}/USDT" for symbol in all_symbols_in_play if symbol != 'USDT' and f"{symbol}/USDT" in exchange.markets]
        
        tickers = {}
        if markets_to_fetch:
            tickers = exchange.fetch_tickers(markets_to_fetch)

        # Build the snapshot data
        snapshot_data = {}
        for symbol, amount in current_balances.items():
            if symbol == 'USDT':
                usd_value = amount
            else:
                market = f"{symbol}/USDT"
                usd_value = amount * tickers.get(market, {}).get('last', 0)
            snapshot_data[symbol] = {'balance': amount, 'usd_value': usd_value}
        
        # Log it to the historian
        historian.log_portfolio_snapshot(final_run_id, snapshot_data)
        print("Successfully logged final portfolio snapshot.")
    except Exception as e:
        print(f"  -> WARNING: Could not log final portfolio snapshot: {e}")

def main():
    """The main function to run the rebalancing bot."""
    # --- NEW: Add argument parser for selective basket trading ---
    parser = argparse.ArgumentParser(description="A simple crypto rebalancing bot.")
    parser.add_argument('--baskets', nargs='+', help='A list of specific baskets to trade (e.g., SATELLITE_MOMENTUM). If not provided, all baskets will be rebalanced.')
    args = parser.parse_args()
    baskets_to_trade = args.baskets

    print("="*50 + "\n      INITIALIZING QUANTFOLIO TRADER\n" + "="*50)

    # --- NEW: Initialize Historian and create a unique ID for this run ---
    historian.setup_database()
    run_id = f"run_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    print(f"Starting Run ID: {run_id}")

    # --- REFACTORED: 1. Load Target Portfolio from artifact ---
    print(f"Loading target portfolio from {TARGET_ALLOCATIONS_FILE}...")
    try:
        target_portfolio_df = pd.read_json(TARGET_ALLOCATIONS_FILE)
    except FileNotFoundError:
        print(f"ERROR: Target allocations file not found. Please run data_analyzer.py first.")
        return
    except Exception as e:
        print(f"ERROR: Could not read or parse the target allocations file: {e}")
        return

    if target_portfolio_df.empty:
        print("\nTarget portfolio is empty. Nothing to do. Exiting.")
        return
    print("Successfully loaded target portfolio plan.")

    # --- 2. Connect to Exchange ---
    # ... (no changes in this section) ...
    print("Connecting to KuCoin...")
    try:
        exchange = ccxt.kucoin({
            'apiKey': config.KUCOIN_API_KEY,
            'secret': config.KUCOIN_API_SECRET,
            'password': config.KUCOIN_API_PASSPHRASE,
        })
        exchange.load_markets()
        print("Successfully connected to KuCoin.")
    except Exception as e:
        print(f"ERROR: Could not connect to exchange: {e}")
        return

    # --- 3. Filter & 4. Re-normalize ---
    # ... (no changes in these sections) ...
    print("\nValidating target assets against the exchange...")
    initial_targets = target_portfolio_df.set_index('symbol')['target_weight'].to_dict()
    tradable_targets = {}
    
    for symbol, weight in initial_targets.items():
        market = f"{symbol}/USDT"
        if market in exchange.markets:
            tradable_targets[symbol] = weight
        else:
            print(f"  -> WARNING: Target asset {symbol} is not tradable on KuCoin. It will be ignored.")
    
    total_tradable_weight = sum(tradable_targets.values())
    
    target_allocations = {}
    for symbol, weight in tradable_targets.items():
        normalized_weight = weight / total_tradable_weight
        target_allocations[symbol] = PORTFOLIO_USD_VALUE * normalized_weight

    all_target_symbols = list(target_allocations.keys())

    print("\n--- Final Tradable Target Allocations (USD) ---")
    pprint.pprint(target_allocations)
    print("----------------------------------------------\n")

    final_target_df = pd.DataFrame.from_dict(tradable_targets, orient='index', columns=['target_weight']).reset_index().rename(columns={'index': 'symbol'})
    
    # Merge with the original df to get the basket name
    final_target_df = pd.merge(final_target_df, target_portfolio_df[['symbol', 'basket', 'reason']], on='symbol', how='left')
    
    if not DRY_RUN:
        historian.log_target_allocations(run_id, final_target_df)
        print("Successfully logged target portfolio plan to historian.")

    # --- 5. Fetch Current Balances ---
    print("Fetching current portfolio balances (from Trading Account)...")
    try:
        balance = exchange.fetch_balance()
        current_balances = { asset: amount for asset, amount in balance['total'].items() if amount > 0 }
        print("--- Current Balances ---")
        pprint.pprint(current_balances)
        print("------------------------\n")
    except Exception as e:
        print(f"ERROR: Could not fetch balances: {e}")
        return

    # --- 6. Define Trading Universe & Calculate Deltas ---
    print("Calculating required trades...")
    orders_to_execute = []

    internal_targets = {} # Will be used for basket-scoped trades

    # --- NEW: Determine the "trade universe" based on the --baskets flag ---
    trade_universe = set()
    if baskets_to_trade:
        print(f"\nPartial, self-funded run for baskets: {', '.join(baskets_to_trade)}")
        all_baskets_in_file = set(target_portfolio_df['basket'].unique())
        
        # Validate that requested baskets exist in the file
        valid_baskets_to_trade = set(baskets_to_trade) & all_baskets_in_file
        if not valid_baskets_to_trade:
            print(f"ERROR: None of the requested baskets {baskets_to_trade} found in {TARGET_ALLOCATIONS_FILE}. Exiting.")
            return

        # Task 2: Define the Complete trade_universe
        new_basket_symbols = set(target_portfolio_df[target_portfolio_df['basket'].isin(valid_baskets_to_trade)]['symbol'])
        old_basket_symbols = set(historian.get_symbols_for_basket_from_latest_run(list(valid_baskets_to_trade)))
        trade_universe = new_basket_symbols | old_basket_symbols
        print(f"  -> Trade universe defined with {len(trade_universe)} symbols: {sorted(list(trade_universe))}")

    else: # Full run
        print("\nFull portfolio rebalance run.")
        trade_universe = set(all_target_symbols + list(current_balances.keys()))

    # Fetch prices for all symbols we might interact with
    symbols_to_fetch_prices_for = [s for s in trade_universe if s != 'USDT']
    
    tickers = {}
    if symbols_to_fetch_prices_for:
        markets_to_fetch = [f"{symbol}/USDT" for symbol in symbols_to_fetch_prices_for if f"{symbol}/USDT" in exchange.markets]
        if markets_to_fetch:
            tickers = exchange.fetch_tickers(markets_to_fetch)
        else:
            print("  -> No tradable markets found for the symbols in the trade universe.")

    # --- NEW: Log Portfolio Snapshot ---
    snapshot_data = {}
    for symbol, amount in current_balances.items():
        if symbol == 'USDT':
            usd_value = amount
        else:
            market = f"{symbol}/USDT"
            usd_value = amount * tickers.get(market, {}).get('last', 0)
        snapshot_data[symbol] = {'balance': amount, 'usd_value': usd_value}
    
    if not DRY_RUN:
        historian.log_portfolio_snapshot(run_id, snapshot_data)
        print("Successfully logged portfolio snapshot to historian.")

    # --- NEW: Calculate basket capital and internal targets if doing a partial run ---
    if baskets_to_trade:
        # Task 3: Implement Nuanced BasketCapital Calculation and Internal Targets
        basket_capital_usd = 0
        print("\nCalculating nuanced capital for self-funded basket rebalance...")
        valid_baskets_to_trade = set(baskets_to_trade)
        new_basket_symbols = set(target_portfolio_df[target_portfolio_df['basket'].isin(valid_baskets_to_trade)]['symbol'])
        previous_target_df = _get_previous_allocations()
        total_portfolio_usd = sum(v['usd_value'] for v in snapshot_data.values())

        if previous_target_df.empty:
            print("  -> WARNING: Could not find previous allocation plan. Capital calculation may be inaccurate for partially divested assets.")

        # Stage 1: Calculate capital from divested/held assets and set their targets
        for symbol in trade_universe:
            if symbol == 'USDT': continue
            market = f"{symbol}/USDT"
            
            current_amount = current_balances.get(symbol, 0)
            current_usd_value = current_amount * tickers[market]['last'] if market in tickers else 0

            is_in_old = symbol in old_basket_symbols
            is_in_new = symbol in new_basket_symbols
            is_in_any_new_target = symbol in all_target_symbols

            # Case 1: Partial Divestment (asset moved from traded basket to another)
            if is_in_old and not is_in_new and is_in_any_new_target and not previous_target_df.empty:
                prev_weight = previous_target_df[previous_target_df['symbol'] == symbol]['target_weight'].sum()
                curr_weight = final_target_df[final_target_df['symbol'] == symbol]['target_weight'].sum()
                weight_reduction = prev_weight - curr_weight
                capital_released = max(0, weight_reduction * PORTFOLIO_USD_VALUE)
                print(f"  -> Partial Divestment: Releasing ${capital_released:.2f} from '{symbol}' (weight change: {prev_weight:.2%} -> {curr_weight:.2%})")
                basket_capital_usd += capital_released
                # Set target to keep the non-divested portion
                new_target_value = curr_weight * PORTFOLIO_USD_VALUE
                internal_targets[symbol] = new_target_value

            # Case 2: Full Divestment (asset dropped from portfolio entirely)
            elif is_in_old and not is_in_any_new_target:
                if current_usd_value > 0:
                    print(f"  -> Full Divestment: Releasing full value of '{symbol}' (${current_usd_value:.2f})")
                basket_capital_usd += current_usd_value
                internal_targets[symbol] = 0 # Target is zero

            # Case 3: Asset is staying in the basket or is being newly added.
            else:
                if current_usd_value > 0:
                    print(f"  -> Active Capital: Including full value of '{symbol}' (${current_usd_value:.2f})")
                basket_capital_usd += current_usd_value
        
        print(f"  -> Total capital in scope for rebalance: ${basket_capital_usd:.2f}")

        # Stage 2: Allocate the collected capital to the new basket assets
        if new_basket_symbols and basket_capital_usd > 0:
            print(f"\nDeploying capital to {len(new_basket_symbols)} target assets...")
            target_per_asset = basket_capital_usd / len(new_basket_symbols)
            print(f"  -> Each asset will be targeted to ${target_per_asset:.2f}.")
            for symbol in new_basket_symbols:
                internal_targets[symbol] = target_per_asset # This overwrites the temporary value for assets that are staying

    # --- REFACTORED: Unified delta calculation loop ---
    for symbol in sorted(list(trade_universe)): # Sort for deterministic order
        if symbol == 'USDT': 
            continue

        market = f"{symbol}/USDT"
        if market not in tickers:
            # Only warn if it was a target or if we hold it (and it's not being preserved)
            if symbol in all_target_symbols or (symbol in current_balances and symbol in trade_universe):
                 print(f"  -> WARNING: Cannot trade '{symbol}' as its market '{market}' was not found.")
            continue

        current_amount = current_balances.get(symbol, 0)
        current_usd_value = current_amount * tickers[market]['last']
        
        # --- MODIFIED: Use internal targets for basket-scoped trades ---
        if baskets_to_trade:
            target_usd_value = internal_targets.get(symbol, 0)
        else:
            target_usd_value = target_allocations.get(symbol, 0)

        delta_usd = target_usd_value - current_usd_value

        # Check for SELL action
        if delta_usd < -config.REBALANCE_THRESHOLD_USD:
            usd_to_sell = abs(delta_usd)
            amount_to_sell = usd_to_sell / tickers[market]['last']
            holding_change_pct = (amount_to_sell / current_amount) * 100 if current_amount > 0 else 100.0
            orders_to_execute.append({
                'symbol': market, 'side': 'sell', 'amount': amount_to_sell, 'price': tickers[market]['last'],
                'usd_value': usd_to_sell, 'holding_change_pct': holding_change_pct
            })
        
        # Check for BUY action
        elif delta_usd > config.REBALANCE_THRESHOLD_USD:
            usd_to_buy = delta_usd
            amount_to_buy = usd_to_buy / tickers[market]['last']
            holding_change_pct = (usd_to_buy / target_usd_value) * 100 if target_usd_value > 0 else 100.0
            orders_to_execute.append({
                'symbol': market, 'side': 'buy', 'amount': amount_to_buy, 'price': tickers[market]['last'],
                'usd_value': usd_to_buy, 'holding_change_pct': holding_change_pct
            })

    # --- 7. Execute Trades ---
    print(f"\n--- Planned Trades (Dry Run: {DRY_RUN}) ---")
    if not orders_to_execute:
        print("No trades needed. Portfolio is already aligned with the target.")
    else:
        for order in orders_to_execute:
            # NEW: Add a description of the trade's scale
            change_desc = ""
            if 'holding_change_pct' in order:
                if order['side'] == 'sell':
                    change_desc = f" (selling {order['holding_change_pct']:.1f}% of holding)"
                else: # buy
                    change_desc = f" (buying {order['holding_change_pct']:.1f}% of target)"
            print(f"  -> {order['side'].upper()} ${order['usd_value']:.2f} of {order['symbol']} ({order['amount']:.6f} units @ ~${order['price']:.4f}){change_desc}")
            if not DRY_RUN:
                try:
                    print(f"      EXECUTING TRADE: {order['symbol']}")
                    # Note: Using create_market_order for simplicity as in original code
                    trade_result = exchange.create_market_order(order['symbol'], order['side'], order['amount'])
                    
                    # --- NEW: Log the trade to the historian AFTER successful execution ---
                    historian.log_trade(run_id, order['symbol'], order['side'], order['amount'], order['price'], order['usd_value'])
                    print(f"      SUCCESS: Logged trade to historian.")
                    
                    time.sleep(1) # Pause between trades
                except Exception as e:
                    print(f"      ERROR EXECUTING TRADE for {order['symbol']}: {e}")
    

    if not DRY_RUN and orders_to_execute:
        print("\nLogging final portfolio state...")
        time.sleep(5) # Give the exchange a few seconds to settle balances
        log_final_snapshot(exchange, run_id)

    print("--------------------------------------\n")
    print("="*50 + "\n      QUANTFOLIO TRADER RUN COMPLETE\n" + "="*50)

if __name__ == "__main__":
    # The main function is now called after parsing arguments
    main()