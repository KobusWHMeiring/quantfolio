# explore_cache.py
import pickle
import pandas as pd

# --- CONFIGURATION ---
# Point this to the file you want to inspect
FILE_TO_INSPECT = 'all_protocols.pkl' # Or 'all_protocols.pkl'

# --- SCRIPT ---
print(f"--- Inspecting Cache File: {FILE_TO_INSPECT} ---")

try:
    with open(FILE_TO_INSPECT, 'rb') as f:
        data = pickle.load(f)

    print(f"Successfully loaded file. Object type: {type(data)}")

    if isinstance(data, dict):
        print(f"File is a dictionary with {len(data)} items.")
        first_key = next(iter(data))
        print(f"\nExample Key: '{first_key}'")
        first_value = data[first_key]
        print(f"Example Value Type: {type(first_value)}")
        if isinstance(first_value, pd.DataFrame):
            print("Value is a pandas DataFrame. Details:")
            print("Columns:", first_value.columns.tolist())
            print("Index Type:", type(first_value.index))
            print("\nFirst 5 rows of data for this item:")
            print(first_value.head())

    elif isinstance(data, list):
        print(f"File is a list with {len(data)} items.")
        first_item = data[0]
        print(f"\nExample Item Type: {type(first_item)}")
        print("Example Item:", first_item)

    elif isinstance(data, pd.DataFrame):
         print(f"File is a pandas DataFrame with shape {data.shape}.")
         print("Columns:", data.columns.tolist())
         print("Index Type:", type(data.index))
         print("\nFirst 5 rows of data:")
         print(data.head())

except Exception as e:
    print(f"!!! ERROR: Could not inspect file. Reason: {e}")