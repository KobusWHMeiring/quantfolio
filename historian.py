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
    
    # --- NEW: Table to store all data artifacts for a run for backtesting ---
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS analysis_artifacts (
        artifact_id INTEGER PRIMARY KEY AUTOINCREMENT,
        run_id TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        artifact_name TEXT NOT NULL,
        data_blob TEXT NOT NULL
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

def log_analysis_artifact(run_id, artifact_name, data, artifact_date=None):
    """
    Logs a data artifact (e.g., config dict, DataFrame) for a specific analysis run.
    This is designed to be robust and not interrupt the main process on failure.
    
    Args:
        run_id (str): The unique ID for the analysis run.
        artifact_name (str): A descriptive name for the artifact.
        data (pd.DataFrame or dict): The data to be serialized and stored.
        artifact_date (datetime, optional): The historical timestamp for backfilling.
    """
    try:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        timestamp = (artifact_date or datetime.utcnow()).isoformat()

        data_blob = None
        if isinstance(data, pd.DataFrame):
            data_blob = data.to_json(orient='split', indent=2)
        elif isinstance(data, dict):
            data_blob = json.dumps(data, indent=2, default=str)
        else:
            print(f"!!! ARTIFACT LOGGING WARNING: Unsupported data type for artifact '{artifact_name}': {type(data)}")
            return

        cursor.execute('''
        INSERT INTO analysis_artifacts (run_id, timestamp, artifact_name, data_blob)
        VALUES (?, ?, ?, ?)
        ''', (run_id, timestamp, artifact_name, data_blob))
        conn.commit()
        conn.close()
        print(f"  -> Artifact saved: '{artifact_name}'")
    except Exception as e:
        print(f"!!! ARTIFACT LOGGING FAILED for '{artifact_name}' !!!")
        print(f"  -> Error: {e}")

def check_run_exists(run_id):
    """
    Checks if any artifacts for a given run_id already exist in the database.
    
    Args:
        run_id (str): The run_id to check for (e.g., 'backfill_2023-10-01').
        
    Returns:
        bool: True if the run exists, False otherwise.
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    try:
        query = "SELECT 1 FROM analysis_artifacts WHERE run_id = ? LIMIT 1"
        cursor.execute(query, (run_id,))
        exists = cursor.fetchone() is not None
        return exists
    except Exception as e:
        print(f"  -> DB WARNING: Could not check if run exists: {e}")
        return False
    finally:
        conn.close()

def get_runs_in_range(start_date_str, end_date_str):
    """
    Retrieves a list of run IDs and their timestamps within a given date range.

    Args:
        start_date_str (str): Start date in 'YYYY-MM-DD' format.
        end_date_str (str): End date in 'YYYY-MM-DD' format.

    Returns:
        list: A list of (run_id, timestamp_str) tuples, sorted chronologically.
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    # Timestamps are stored as ISO strings, so string comparison works.
    query = """
        SELECT DISTINCT run_id, timestamp 
        FROM analysis_artifacts 
        WHERE timestamp >= ? AND timestamp < ? 
        ORDER BY timestamp ASC
    """
    try:
        # To make the end date inclusive, we find the start of the next day.
        end_date_dt = datetime.strptime(end_date_str, '%Y-%m-%d')
        end_date_exclusive_str = (end_date_dt + timedelta(days=1)).isoformat()

        cursor.execute(query, (start_date_str, end_date_exclusive_str))
        runs = cursor.fetchall()
        return runs
    except Exception as e:
        print(f"Error fetching runs from historian: {e}")
        return []
    finally:
        conn.close()

def get_artifacts_for_run(run_id, artifact_name_pattern):
    """
    Retrieves and deserializes artifacts for a given run_id that match a name pattern (e.g., 'raw_universe_df_%').

    Returns:
        dict: A dictionary where keys are artifact names and values are the deserialized objects (DataFrame or dict).
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    query = "SELECT artifact_name, data_blob FROM analysis_artifacts WHERE run_id = ? AND artifact_name LIKE ?"
    
    deserialized_artifacts = {}
    try:
        cursor.execute(query, (run_id, artifact_name_pattern))
        artifacts = cursor.fetchall()
        for name, blob in artifacts:
            data = json.loads(blob)
            # Reconstruct pandas DataFrame if it was stored in 'split' format
            if isinstance(data, dict) and 'columns' in data and 'data' in data:
                deserialized_artifacts[name] = pd.DataFrame(data['data'], columns=data['columns'])
            else: # Assumes it's a dict or list-of-dicts from a simple json.dump
                deserialized_artifacts[name] = data
        return deserialized_artifacts
    except Exception as e:
        print(f"Error fetching artifacts for run '{run_id}': {e}")
        return {}
    finally:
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

# --- NEW: Function to get historical basket composition ---
def get_symbols_for_basket_from_latest_run(basket_names):
    """
    Finds the symbols associated with specific baskets from the most recent run.
    
    Args:
        basket_names (list): A list of basket names to look for.

    Returns:
        list: A list of symbols that were in the specified baskets in the last run.
    """
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    # Find the most recent run_id from the target_allocations table
    cursor.execute("SELECT run_id FROM target_allocations ORDER BY timestamp DESC LIMIT 1")
    result = cursor.fetchone()
    
    if not result:
        conn.close()
        print("  -> Historian: No previous runs found in target_allocations table.")
        return []
        
    latest_run_id = result[0]
    
    # --- MODIFIED: Use LIKE to find baskets within combined basket strings ---
    # Build a series of LIKE clauses (e.g., "basket_name LIKE ? OR basket_name LIKE ?")
    if not basket_names:
        return []
    like_clauses = " OR ".join(["basket_name LIKE ?"] * len(basket_names))
    query = f"SELECT DISTINCT symbol FROM target_allocations WHERE run_id = ? AND ({like_clauses})"
    
    # The parameters need to have wildcards added for the LIKE comparison
    # e.g., ['SATELLITE_MOMENTUM'] becomes ['%SATELLITE_MOMENTUM%']
    params = [latest_run_id] + [f"%{name}%" for name in basket_names]

    cursor.execute(query, params)
    symbols = [row[0] for row in cursor.fetchall()]
    conn.close()
    
    return symbols

# Initialize the database on module import
setup_database()
