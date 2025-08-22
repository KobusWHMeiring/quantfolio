import sqlite3
import uuid
from datetime import datetime, timedelta
import pandas as pd
import json
from io import StringIO
from config import HISTORICAL_DATA_CACHE_EXPIRY_DAYS

DB_FILE = "quantfolio_history.db"

def setup_database():
    """Initializes the database and creates tables if they don't exist."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    # Table to log every single executed trade
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS trades (
        trade_id TEXT PRIMARY KEY,
        run_id TEXT,
        timestamp TEXT,
        market TEXT,
        side TEXT,
        amount REAL,
        price REAL,
        usd_value REAL
    )''')
    
    # Table to log a snapshot of the portfolio at the beginning of each run
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS portfolio_snapshots (
        snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT,
        timestamp TEXT,
        asset TEXT,
        balance REAL,
        usd_value REAL
    )''')
    
    # --- NEW: Table for caching historical data ---
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS historical_data_cache (
        cache_key TEXT PRIMARY KEY,
        data_json TEXT,
        last_updated INTEGER
    )''')

    # Table to log the target portfolio plan for each run
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS target_allocations (
        target_id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT,
        timestamp TEXT,
        symbol TEXT,
        basket_name TEXT,
        reason TEXT,
        target_weight REAL
    )''')
    
    conn.commit()
    conn.close()
    print("Historian database initialized successfully.")

def log_trade(run_id, market, side, amount, price, usd_value):
    """Logs a single executed trade to the database."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    cursor.execute('''
    INSERT INTO trades (trade_id, run_id, timestamp, market, side, amount, price, usd_value)
    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (str(uuid.uuid4()), run_id, datetime.utcnow().isoformat(), market, side, amount, price, usd_value))
    conn.commit()
    conn.close()

def log_portfolio_snapshot(run_id, snapshots):
    """Logs the current balance of all assets."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    timestamp = datetime.utcnow().isoformat()
    
    snapshot_data = []
    for asset, data in snapshots.items():
        snapshot_data.append((run_id, timestamp, asset, data['balance'], data['usd_value']))
        
    cursor.executemany('''
    INSERT INTO portfolio_snapshots (run_id, timestamp, asset, balance, usd_value)
    VALUES (?, ?, ?, ?, ?)
    ''', snapshot_data)
    
    conn.commit()
    conn.close()

def log_target_allocations(run_id, target_df):
    """Logs the complete target portfolio plan for a given run."""
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    timestamp = datetime.now().isoformat()
    
    # Ensure columns match the database schema
    log_data = []
    for _, row in target_df.iterrows():
        log_data.append((
            run_id,
            timestamp,
            row['symbol'],
            row.get('basket', 'N/A'), # Use .get for safety
            row.get('reason', 'N/A'),
            row['target_weight']
        ))
        
    cursor.executemany('''
    INSERT INTO target_allocations (run_id, timestamp, symbol, basket_name, reason, target_weight)
    VALUES (?, ?, ?, ?, ?, ?)
    ''', log_data)
    
    conn.commit()
    conn.close()

# --- NEW: Caching logic for historical data ---
def get_cached_historical_data(cache_key, fetch_function, protocol_slug):
    """
    Retrieves historical data from a cache or fetches it if the cache is
    stale or non-existent.

    Args:
        cache_key (str): A unique key for the data (e.g., 'tvl_aave').
        fetch_function (function): The function to call to fetch the data if needed.
        protocol_slug (str): The protocol slug to pass to the fetch_function.

    Returns:
        pd.DataFrame: The requested historical data.
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    expiry_timestamp = datetime.now() - timedelta(days=HISTORICAL_DATA_CACHE_EXPIRY_DAYS)

    cursor.execute("SELECT data_json, last_updated FROM historical_data_cache WHERE cache_key = ?", (cache_key,))
    result = cursor.fetchone()

    if result:
        last_updated = datetime.fromtimestamp(result[1])
        if last_updated > expiry_timestamp:
            print(f"CACHE HIT: Loading '{cache_key}' from cache (updated {last_updated.strftime('%Y-%m-%d')}).")
            conn.close()
            json_string = json.loads(result[0])
            return pd.read_json(StringIO(json_string), orient='split')
        else:
            print(f"CACHE STALE: Data for '{cache_key}' is older than {HISTORICAL_DATA_CACHE_EXPIRY_DAYS} days. Refetching...")
    else:
        print(f"CACHE MISS: No data for '{cache_key}' found. Fetching from API...")

    # If cache miss or stale, fetch new data
    new_data_df = fetch_function(protocol_slug)

    if not new_data_df.empty:
        print(f"  -> SAVING to cache: '{cache_key}'")
        data_json = json.dumps(new_data_df.to_json(orient='split'))
        current_timestamp = int(datetime.now().timestamp())
        
        cursor.execute('''
        INSERT OR REPLACE INTO historical_data_cache (cache_key, data_json, last_updated)
        VALUES (?, ?, ?)
        ''', (cache_key, data_json, current_timestamp))
        conn.commit()

    conn.close()
    return new_data_df

# Initialize the database on module import
setup_database()
