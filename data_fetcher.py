# data_fetcher.py
import requests
import pandas as pd
import time

def get_token_universe(category, limit):
    print(f"Fetching top {limit} tokens from CoinGecko for category: {category}...")
    url = f"https://api.coingecko.com/api/v3/coins/markets"
    params = {
        'vs_currency': 'usd', 'category': category, 'per_page': limit, 'page': 1,
        'order': 'market_cap_desc', 'price_change_percentage': '30d'
    }
    try:
        response = requests.get(url, params=params)
        response.raise_for_status()
        data = response.json()
    except requests.exceptions.RequestException as e:
        print(f"ERROR: Failed to fetch token universe from CoinGecko: {e}")
        return pd.DataFrame()

    cols_to_keep = ['id', 'symbol', 'name', 'current_price', 'market_cap',
                    'fully_diluted_valuation', 'price_change_percentage_30d_in_currency']
    universe_df = pd.DataFrame(data)[cols_to_keep]
    universe_df['symbol'] = universe_df['symbol'].str.upper()
    print(f"Found {len(universe_df)} tokens in universe.")
    return universe_df

def get_protocol_details():
    print("Fetching protocol details (TVL, slug) from DefiLlama...")
    url = "https://api.llama.fi/protocols"
    try:
        response = requests.get(url)
        response.raise_for_status()
        data = response.json()
    except requests.exceptions.RequestException as e:
        print(f"ERROR: Failed to process protocol details from DefiLlama: {e}")
        return pd.DataFrame()
    clean_protocols = [{'gecko_id': p.get('gecko_id'), 'slug': p.get('slug'), 'name': p.get('name'), 'symbol': p.get('symbol'), 'tvl': p.get('tvl', 0)} for p in data if p.get('gecko_id') and p.get('slug')]
    protocols_df = pd.DataFrame(clean_protocols)
    protocols_df['symbol'] = protocols_df['symbol'].str.upper()
    protocols_df.dropna(subset=['gecko_id', 'slug', 'symbol', 'tvl'], inplace=True)
    print(f"Found details for {len(protocols_df)} dApp protocols.")
    return protocols_df

def get_revenue_data():
    print("Fetching dApp Revenue data from DefiLlama's fees endpoint...")
    url = "https://api.llama.fi/overview/fees"
    try:
        response = requests.get(url, params={'type': 'daily'})
        response.raise_for_status()
        data = response.json().get('protocols', [])
    except requests.exceptions.RequestException as e:
        print(f"ERROR: Failed to fetch revenue data from DefiLlama: {e}")
        return pd.DataFrame()
    clean_revenue = [{'slug': p.get('slug'), 'total_revenue_annualized': p.get('total24h', 0) * 365} for p in data if p.get('slug')]
    revenue_df = pd.DataFrame(clean_revenue)
    print(f"Found revenue data for {len(revenue_df)} dApp protocols.")
    return revenue_df


def get_price_change_data(gecko_ids, days=90):
    print(f"Fetching {days}-day price change data for {len(gecko_ids)} tokens...")
    price_changes = {}
    for gecko_id in gecko_ids:
        url = f"https://api.coingecko.com/api/v3/coins/{gecko_id}/market_chart"; params = {'vs_currency': 'usd', 'days': days, 'interval': 'daily'}
        try:
            response = requests.get(url, params=params); response.raise_for_status(); data = response.json()
            prices = data.get('prices', [])
            if len(prices) > 1:
                start_price, end_price = prices[0][1], prices[-1][1]
                if start_price > 0: price_changes[gecko_id] = ((end_price - start_price) / start_price) * 100
            # --- FIX #2: RATE LIMITING ---
            # Increase pause to be more respectful of the free API. This will be slower but will succeed.
            time.sleep(2.5)
        except requests.exceptions.RequestException as e: print(f"  -> WARNING: Could not fetch price history for {gecko_id}: {e}"); continue
    price_df = pd.DataFrame.from_dict(price_changes, orient='index', columns=[f'price_change_{days}d']).reset_index().rename(columns={'index': 'gecko_id'})
    print(f"Successfully fetched price data for {len(price_df)} tokens."); 
    return price_df

def fetch_historical_tvl(protocol_slug):
    """
    Fetches historical Total Value Locked (TVL) data for a given protocol slug
    from the DefiLlama API and returns it as a Pandas DataFrame.
    """
    print(f"Fetching historical TVL for protocol: {protocol_slug}...")
    url = f"https://api.llama.fi/protocol/{protocol_slug}"
    try:
        response = requests.get(url)
        response.raise_for_status()
        data = response.json()

        # Use the top-level 'tvl' key which is already aggregated across all chains.
        # This is more robust and accurate than manually summing from 'chainTvls'.
        tvl_data = data.get("tvl", [])
        if not tvl_data:
            print(f"  -> No historical TVL data found for {protocol_slug}.")
            return pd.DataFrame()

        df = pd.DataFrame(tvl_data)
        df['date'] = pd.to_datetime(df['date'], unit='s')
        df.rename(columns={'totalLiquidityUSD': 'total_tvl_usd'}, inplace=True)

        print(f"  -> Successfully processed {len(df)} daily TVL data points.")
        return df

    except requests.exceptions.RequestException as e:
        print(f"  -> ERROR: Failed to fetch historical TVL for {protocol_slug}: {e}")
        return pd.DataFrame()

def fetch_historical_fees(protocol_slug):
    """
    Fetches historical daily fees/revenue data for a given protocol slug
    from the DefiLlama API and returns it as a Pandas DataFrame.
    """
    print(f"Fetching historical fees for protocol: {protocol_slug}...")
    url = f"https://api.llama.fi/summary/fees/{protocol_slug}"
    try:
        # Use 'dailyFees' to capture user activity, as 'dailyRevenue' can be zero
        # for protocols like Uniswap where the fee switch is off.
        response = requests.get(url, params={'dataType': 'dailyFees'})
        response.raise_for_status()
        data = response.json()

        # The data is in 'totalDataChart' as a list of [timestamp, value]
        fee_data = data.get("totalDataChart", [])
        if not fee_data:
            print(f"  -> No historical fee data found for {protocol_slug}.")
            return pd.DataFrame()

        df = pd.DataFrame(fee_data, columns=['date', 'daily_fees_usd'])
        df['date'] = pd.to_datetime(df['date'], unit='s')
        print(f"  -> Successfully processed {len(df)} daily fee data points.")
        return df

    except requests.exceptions.RequestException as e:
        print(f"  -> ERROR: Failed to fetch historical fees for {protocol_slug}: {e}")
        return pd.DataFrame()