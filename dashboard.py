import streamlit as st
import pandas as pd
import sqlite3
import plotly.express as px
import requests
import json
import ccxt
import config
from pathlib import Path

DB_FILE = "quantfolio_history.db"
ARTIFACTS_DIR = Path("run_artifacts")
GECKO_MAP_FILE = ARTIFACTS_DIR / "gecko_id_map.json"

@st.cache_data(ttl=3600) # Cache for an hour
def load_gecko_id_map():
    """Loads the symbol-to-gecko-id map from the artifact file."""
    try:
        with open(GECKO_MAP_FILE, 'r') as f:
            return json.load(f)
    except FileNotFoundError:
        st.error(f"Could not find the Gecko ID map at {GECKO_MAP_FILE}. Please run the data_analyzer.py script.")
        return {}
    except json.JSONDecodeError:
        st.error(f"Error decoding the JSON from {GECKO_MAP_FILE}. The file may be corrupt.")
        return {}

@st.cache_data(ttl=60) # Cache live balances for 60 seconds
def get_live_balances():
    """Connects to the exchange and fetches live balances from the trading account."""
    print("Fetching live balances from KuCoin...")
    try:
        exchange = ccxt.kucoin({
            'apiKey': config.KUCOIN_API_KEY,
            'secret': config.KUCOIN_API_SECRET,
            'password': config.KUCOIN_API_PASSPHRASE,
        })
        # Fetch from the 'trade' account, which is where assets for trading are held
        balance = exchange.fetch_balance(params={'type': 'trade'})
        live_balances = [{'asset': asset, 'balance': amount} for asset, amount in balance['total'].items() if amount > 0]
        return pd.DataFrame(live_balances)
    except Exception as e:
        st.error(f"Could not connect to exchange to fetch live balances: {e}")
        return pd.DataFrame(columns=['asset', 'balance'])

@st.cache_data(ttl=600)
def get_live_prices(gecko_ids):
    if not gecko_ids: return {}
    ids_string = ",".join(gecko_ids)
    url = f"https://api.coingecko.com/api/v3/simple/price?ids={ids_string}&vs_currencies=usd"
    try:
        response = requests.get(url); response.raise_for_status()
        prices = response.json()
        return {key: value['usd'] for key, value in prices.items()}
    except requests.exceptions.RequestException as e:
        st.error(f"Could not fetch live prices from CoinGecko: {e}"); return {}

@st.cache_data(ttl=60) # Shorten cache for this as it changes with every run
def load_data():
    """Loads all data from the SQLite database."""
    conn = sqlite3.connect(DB_FILE)
    try:
        snapshots_df = pd.read_sql_query("SELECT * FROM portfolio_snapshots", conn)
        snapshots_df['timestamp'] = pd.to_datetime(snapshots_df['timestamp'])
    except pd.io.sql.DatabaseError: snapshots_df = pd.DataFrame()
    try:
        trades_df = pd.read_sql_query("SELECT * FROM trades", conn)
        trades_df['timestamp'] = pd.to_datetime(trades_df['timestamp'])
    except pd.io.sql.DatabaseError: trades_df = pd.DataFrame()
    try:
        targets_df = pd.read_sql_query("SELECT * FROM target_allocations", conn)
        targets_df['timestamp'] = pd.to_datetime(targets_df['timestamp'])
    except pd.io.sql.DatabaseError: targets_df = pd.DataFrame()
    conn.close()
    return snapshots_df, trades_df, targets_df

@st.cache_data(ttl=600)
def get_average_buy_prices(trades_df):
    """Calculates the weighted average buy price for each asset from the trade history."""
    if trades_df.empty or 'side' not in trades_df.columns:
        return {}

    buy_trades = trades_df[trades_df['side'] == 'buy'].copy()
    if buy_trades.empty:
        return {}

    buy_trades['asset'] = buy_trades['market'].apply(lambda x: x.split('/')[0])

    # Calculate total USD spent and total amount bought for each asset
    asset_summary = buy_trades.groupby('asset').agg(
        total_usd_spent=('usd_value', 'sum'),
        total_amount_bought=('amount', 'sum')
    ).reset_index()

    # Avoid division by zero for assets that might have erroneous 'buy' records with 0 amount
    asset_summary = asset_summary[asset_summary['total_amount_bought'] > 0]

    # Calculate the weighted average price
    asset_summary['avg_buy_price'] = asset_summary['total_usd_spent'] / asset_summary['total_amount_bought']

    return pd.Series(asset_summary.avg_buy_price.values, index=asset_summary.asset).to_dict()

def main():
    st.set_page_config(page_title="Quantfolio Dashboard", layout="wide")
    st.title("📈 Quantfolio Live Dashboard")
    
    SYMBOL_TO_GECKO_ID = load_gecko_id_map()
    snapshots_df, trades_df, targets_df = load_data()
    avg_buy_prices = get_average_buy_prices(trades_df)

    st.header("Live Portfolio Value")
    # --- MODIFICATION: Fetch live balances instead of from historical snapshots ---
    balances = get_live_balances()
    
    if balances.empty:
        st.warning("Could not fetch live balances from the exchange. Displaying historical data might be inaccurate.")
        # Fallback to latest snapshot if live fetch fails but we have history
        if not snapshots_df.empty:
            latest_run_id = snapshots_df[~snapshots_df['run_id'].str.contains('_final')]['timestamp'].idxmax()
            run_id = snapshots_df.loc[latest_run_id]['run_id']
            balances = snapshots_df[snapshots_df['run_id'] == run_id][['asset', 'balance']]
        else:
            st.warning("No portfolio data found at all. Run the trader with DRY_RUN = False to begin logging history.")
            return

    symbols_to_fetch = [s for s in balances['asset'] if s not in ['USDT', 'USDC']]
    gecko_ids_to_fetch = [SYMBOL_TO_GECKO_ID.get(s) for s in symbols_to_fetch if SYMBOL_TO_GECKO_ID.get(s)]
    live_prices = get_live_prices(gecko_ids_to_fetch)

    live_data = []
    for _, row in balances.iterrows():
        symbol, balance = row['asset'], row['balance']
        gecko_id = SYMBOL_TO_GECKO_ID.get(symbol)
        price = 1.0 if symbol in ['USDT', 'USDC'] else (live_prices.get(gecko_id, 0))

        # Get avg buy price and calculate P&L
        avg_buy_price = avg_buy_prices.get(symbol, 0)
        pnl_pct = 0.0
        if avg_buy_price > 0 and price > 0:
            pnl_pct = ((price - avg_buy_price) / avg_buy_price) * 100

        live_data.append({
            'asset': symbol, 'balance': balance, 'live_price_usd': price, 
            'live_value_usd': balance * price, 'avg_buy_price_usd': avg_buy_price,
            'unrealized_pnl_pct': pnl_pct
        })
    
    live_portfolio_df = pd.DataFrame(live_data)
    current_total_value = live_portfolio_df['live_value_usd'].sum()
    st.metric(label="Total Portfolio Value (USD)", value=f"${current_total_value:,.2f}")
    
    display_df = live_portfolio_df.copy()

    st.header("Allocation by Strategy")
    if not targets_df.empty and not live_portfolio_df.empty:
        latest_target_run_id = targets_df.loc[targets_df['timestamp'].idxmax()]['run_id']
        latest_target = targets_df[targets_df['run_id'] == latest_target_run_id]
        
        display_df = pd.merge(display_df, latest_target[['symbol', 'basket_name', 'reason']], left_on='asset', right_on='symbol', how='left')
        display_df['basket_name'].fillna('Legacy / Uncategorized', inplace=True)
        display_df['reason'].fillna('N/A', inplace=True)
        
        fig = px.sunburst(display_df, path=['basket_name', 'asset'], values='live_value_usd', title='Live Portfolio Breakdown by Strategy Basket', hover_data=['reason'])
        fig.update_traces(textinfo="label+percent parent")
        st.plotly_chart(fig, use_container_width=True)
    else:
        st.info("No target allocation data found. Perform one live run (DRY_RUN = False) to see this chart.")

    # --- NEW: Create three tabs, including one for allocation history ---
    tab1, tab2, tab3 = st.tabs(["Detailed Live Holdings", "Historical Trades", "Target Allocation History"])

    with tab1:
        st.subheader("Current Asset Breakdown")
        
        # Rename columns for a cleaner display
        display_df.rename(columns={
            'asset': 'Asset',
            'balance': 'Balance',
            'live_price_usd': 'Live Price (USD)',
            'live_value_usd': 'Live Value (USD)',
            'avg_buy_price_usd': 'Avg. Buy Price (USD)',
            'unrealized_pnl_pct': 'Unrealized P&L (%)',
            'basket_name': 'Strategy Basket',
        }, inplace=True)

        st.dataframe(
            display_df[display_df['Live Value (USD)'] > 0.01].sort_values(by="Live Value (USD)", ascending=False),
            use_container_width=True,
            hide_index=True,
            column_order=[
                'Asset', 'Live Value (USD)', 'Unrealized P&L (%)', 'Live Price (USD)', 
                'Avg. Buy Price (USD)', 'Balance', 'Strategy Basket'
            ],
            column_config={
                "Live Value (USD)": st.column_config.NumberColumn(format="$%.2f"),
                "Live Price (USD)": st.column_config.NumberColumn(format="$%.4f"),
                "Avg. Buy Price (USD)": st.column_config.NumberColumn(format="$%.4f"),
                "Unrealized P&L (%)": st.column_config.ProgressColumn(
                    "Unrealized P&L (%)",
                    format="%.2f%%",
                    # Min/max will be inferred from data for auto-scaling
                ),
                "Balance": st.column_config.NumberColumn(format="%.4f"),
            }
        )

    with tab2:
        st.subheader("Complete Trade History")
        if not trades_df.empty:
            st.dataframe(trades_df.sort_values(by="timestamp", ascending=False), use_container_width=True)
        else:
            st.info("No trades have been logged in the database yet.")

    # --- NEW: Logic for the historical allocations tab ---
    with tab3:
        st.subheader("Historical Target Allocations")
        if not targets_df.empty:
            # Create a user-friendly selector based on the run's timestamp
            run_timestamps = targets_df[['run_id', 'timestamp']].drop_duplicates(subset='run_id').sort_values(by='timestamp', ascending=False)
            run_timestamps['display_str'] = run_timestamps['timestamp'].dt.strftime('%Y-%m-%d %H:%M:%S UTC')
            
            # Create a map from the display string back to the run_id
            display_to_run_id_map = pd.Series(run_timestamps.run_id.values, index=run_timestamps.display_str).to_dict()

            selected_display_str = st.selectbox(
                "Select a historical run to view its target plan:",
                options=run_timestamps['display_str']
            )
            
            selected_run_id = display_to_run_id_map[selected_display_str]
            
            # Filter the dataframe and prepare it for display
            historical_target_df = targets_df[targets_df['run_id'] == selected_run_id].copy()
            
            # FIX: Convert weight to percentage BEFORE passing to the dataframe widget
            historical_target_df['target_weight'] *= 100

            historical_target_df.rename(columns={
                'symbol': 'Symbol',
                'basket_name': 'Basket',
                'reason': 'Reason for Selection',
                'target_weight': 'Target Weight'
            }, inplace=True)
            
            st.dataframe(
                historical_target_df[['Symbol', 'Basket', 'Target Weight', 'Reason for Selection']],
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Target Weight": st.column_config.ProgressColumn(
                        "Target Weight",
                        format="%.2f%%",
                        min_value=0,
                        max_value=100, # FIX: The max should always be 100 for a percentage scale
                    )
                }
            )

        else:
            st.info("No target allocation history has been logged in the database yet.")


if __name__ == "__main__":
    main()