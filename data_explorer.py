import pandas as pd
import plotly.express as px
from datetime import timedelta

import historian
import data_fetcher

def analyze_tvl_growth(protocol_slug='aave'):
    """
    Fetches historical TVL, calculates growth, and plots the data.
    """
    print(f"\n--- Analyzing TVL Growth for: {protocol_slug.upper()} ---")
    cache_key = f"tvl_{protocol_slug}"
    
    # Use the historian to get cached or fresh data
    tvl_df = historian.get_cached_historical_data(cache_key, data_fetcher.fetch_historical_tvl, protocol_slug)

    if tvl_df.empty or len(tvl_df) < 2:
        print("  -> Not enough data to perform TVL analysis.")
        return

    # --- Suggestion 1: Calculate 90-Day TVL Growth Rate ---
    tvl_df = tvl_df.sort_values('date').reset_index(drop=True)
    latest_record = tvl_df.iloc[-1]
    ninety_days_ago = latest_record['date'] - timedelta(days=90)

    # Find the closest data point to 90 days ago
    past_records = tvl_df[tvl_df['date'] <= ninety_days_ago]
    if not past_records.empty:
        past_record = past_records.iloc[-1]
        
        growth_pct = ((latest_record['total_tvl_usd'] - past_record['total_tvl_usd']) / past_record['total_tvl_usd']) * 100
        
        print(f"  -> INSIGHT: 90-Day TVL Growth: {growth_pct:+.2f}%")
        print(f"     - From ${past_record['total_tvl_usd']:,.0f} on {past_record['date'].date()}")
        print(f"     - To   ${latest_record['total_tvl_usd']:,.0f} on {latest_record['date'].date()}")
    else:
        print("  -> INSIGHT: Not enough historical data to calculate 90-day growth.")

    # Plot the data
    fig = px.line(tvl_df, x='date', y='total_tvl_usd', title=f'Historical TVL for {protocol_slug.upper()}')
    fig.update_layout(yaxis_title="Total Value Locked (USD)")
    print("  -> Displaying interactive chart...")
    fig.show()


def analyze_fee_momentum(protocol_slug='uniswap'):
    """
    Fetches historical fees, calculates momentum, and plots the data.
    """
    print(f"\n--- Analyzing Fee/Revenue Momentum for: {protocol_slug.upper()} ---")
    cache_key = f"fees_{protocol_slug}"

    # Use the historian to get cached or fresh data
    fees_df = historian.get_cached_historical_data(cache_key, data_fetcher.fetch_historical_fees, protocol_slug)

    if fees_df.empty or len(fees_df) < 30:
        print("  -> Not enough data to perform fee analysis (requires 30 days).")
        return

    # --- Suggestion 2: Calculate 30-Day Fee Momentum ---
    fees_df = fees_df.sort_values('date').reset_index(drop=True)
    fees_df['fees_ma_30d'] = fees_df['daily_fees_usd'].rolling(window=30).mean()

    latest_record = fees_df.iloc[-1]
    latest_fee = latest_record['daily_fees_usd']
    latest_ma = latest_record['fees_ma_30d']

    momentum = ((latest_fee - latest_ma) / latest_ma) * 100 if latest_ma > 0 else 0
    print(f"  -> INSIGHT: Daily revenue is {abs(momentum):.2f}% {'above' if momentum > 0 else 'below'} its 30-day average.")
    print(f"     - Latest Daily Revenue: ${latest_fee:,.0f}")
    print(f"     - 30-Day Avg Revenue:   ${latest_ma:,.0f}")

    # Plot the data
    fig = px.line(fees_df, x='date', y=['daily_fees_usd', 'fees_ma_30d'], title=f'Daily Fees & 30-Day Moving Average for {protocol_slug.upper()}')
    fig.update_layout(yaxis_title="Daily Fees (USD)", legend_title_text='Metric')
    print("  -> Displaying interactive chart...")
    fig.show()

if __name__ == "__main__":
    analyze_tvl_growth()
    analyze_fee_momentum()

