# trader.py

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

# --- CORE SETTINGS ---
PORTFOLIO_USD_VALUE = 1140
DRY_RUN = True # Set to True for safety during testing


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

    # --- 6. Calculate Deltas and Generate Orders ---
    print("Calculating required trades...")
    orders_to_execute = []
    
    all_symbols_in_play = list(set(all_target_symbols + list(current_balances.keys())))
    # Ensure USDT is not in the list for fetching tickers
    symbols_to_fetch_prices_for = [s for s in all_symbols_in_play if s != 'USDT']
    
    tickers = {}
    if symbols_to_fetch_prices_for:
        markets_to_fetch = [f"{symbol}/USDT" for symbol in symbols_to_fetch_prices_for if f"{symbol}/USDT" in exchange.markets]
        if markets_to_fetch:
            tickers = exchange.fetch_tickers(markets_to_fetch)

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

    # (The rest of the delta calculation logic is the same)
    for symbol, amount in current_balances.items():
        if symbol == 'USDT': continue
        market = f"{symbol}/USDT"
        if market not in tickers: continue

        current_usd_value = amount * tickers[market]['last']
        target_usd_value = target_allocations.get(symbol, 0)

        if current_usd_value > target_usd_value:
            usd_to_sell = current_usd_value - target_usd_value
            if usd_to_sell > config.REBALANCE_THRESHOLD_USD: # Avoid tiny, costly trades
                amount_to_sell = usd_to_sell / tickers[market]['last']
                orders_to_execute.append({'symbol': market, 'side': 'sell', 'amount': amount_to_sell, 'price': tickers[market]['last'], 'usd_value': usd_to_sell})

    for symbol, target_usd_value in target_allocations.items():
        market = f"{symbol}/USDT"
        if market not in tickers: continue

        current_amount = current_balances.get(symbol, 0)
        current_usd_value = current_amount * tickers[market]['last']
        
        if current_usd_value < target_usd_value:
            usd_to_buy = target_usd_value - current_usd_value
            if usd_to_buy > config.REBALANCE_THRESHOLD_USD: # Avoid tiny, costly trades
                amount_to_buy = usd_to_buy / tickers[market]['last']
                orders_to_execute.append({'symbol': market, 'side': 'buy', 'amount': amount_to_buy, 'price': tickers[market]['last'], 'usd_value': usd_to_buy})

    # --- 7. Execute Trades ---
    print(f"\n--- Planned Trades (Dry Run: {DRY_RUN}) ---")
    if not orders_to_execute:
        print("No trades needed. Portfolio is already aligned with the target.")
    else:
        for order in orders_to_execute:
            print(f"  -> {order['side'].upper()} ${order['usd_value']:.2f} of {order['symbol']} ({order['amount']:.6f} units @ ~${order['price']:.4f})")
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
    main()