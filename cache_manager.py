import pandas as pd
import os
from datetime import datetime, date
from pathlib import Path

CACHE_DIR = Path("cache")
CACHE_DIR.mkdir(exist_ok=True) # Ensure the directory exists

def get_cached_data(file_name, fetch_function, *args, **kwargs):
    """
    A generic wrapper to get data from a cache file or fetch it if the cache is stale or missing.

    :param file_name: The name of the cache file (e.g., 'protocol_details.json').
    :param fetch_function: The function to call to get the data if not cached (e.g., data_fetcher.get_protocol_details).
    :param args: Positional arguments to pass to the fetch_function.
    :param kwargs: Keyword arguments to pass to the fetch_function.
    :return: A pandas DataFrame with the data.
    """
    cache_path = CACHE_DIR / file_name
    
    # Check if a valid cache file from today exists
    if cache_path.exists():
        file_mod_time = datetime.fromtimestamp(cache_path.stat().st_mtime)
        if file_mod_time.date() == date.today():
            print(f"Loading fresh data from cache: {file_name}")
            # Use orient='records' for robust JSON to DataFrame conversion
            return pd.read_json(cache_path, orient='records')

    # If no valid cache, fetch the data from the source
    print(f"No valid cache found for {file_name}. Fetching from API...")
    df = fetch_function(*args, **kwargs)

    # Save the newly fetched data to the cache if it's not empty
    if not df.empty:
        df.to_json(cache_path, orient='records', indent=4)
        print(f"Saved new data to cache: {file_name}")
        
    return df