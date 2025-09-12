import pickle
import pandas as pd
from pathlib import Path
import sys

class CacheImporter:
    """
    A utility to load a legacy 'master_dataset.pkl' file and reconstruct
    point-in-time data snapshots for backtesting purposes.
    """

    def __init__(self, path_to_cache_file: str, path_to_protocols_file: str):
        """
        Initializes the importer by loading the master dataset and protocol metadata.

        Args:
            path_to_cache_file (str): The full path to the master_dataset.pkl file.
            path_to_protocols_file (str): The full path to the all_protocols.pkl file.
        """
        self.master_dataset = {}
        self.metadata_map = {}

        try:
            # Load master dataset
            cache_path = Path(path_to_cache_file)
            with open(cache_path, 'rb') as f:
                self.master_dataset = pickle.load(f)
            print(f"✅ CacheImporter: Loaded {len(self.master_dataset)} assets from '{cache_path.name}'.")

            # Load protocols file and create metadata map
            protocols_path = Path(path_to_protocols_file)
            with open(protocols_path, 'rb') as f:
                protocols_df = pickle.load(f)

            # --- MODIFIED: Robustly find and clean the identifier column ---
            # 1. Ensure a single, definitive 'gecko_id' column exists.
            if 'gecko_id' not in protocols_df.columns:
                if 'id' in protocols_df.columns:
                    print("  -> Found 'id' column, renaming to 'gecko_id' for standardization.")
                    protocols_df.rename(columns={'id': 'gecko_id'}, inplace=True)
                else:
                    raise ValueError("Protocols file is missing a required identifier column ('gecko_id' or 'id').")

            # 2. Check for other required columns
            if 'symbol' not in protocols_df.columns or 'name' not in protocols_df.columns:
                 raise ValueError(f"Protocols file '{protocols_path.name}' is missing required columns ('symbol', 'name').")

            # 3. Now, safely clean the guaranteed 'gecko_id' Series.
            protocols_df['gecko_id'] = protocols_df['gecko_id'].astype(str).str.strip().str.lower()

            # 4. Create the map, ensuring the index is unique
            protocols_df = protocols_df[['gecko_id', 'symbol', 'name']].dropna(subset=['gecko_id'])
            
            # Handle potential duplicate gecko_ids after cleaning, which would cause to_dict to fail
            if protocols_df['gecko_id'].duplicated().any():
                num_duplicates = protocols_df['gecko_id'].duplicated().sum()
                print(f"  -> INFO: Found and removed {num_duplicates} duplicate gecko_id entries from protocols metadata.")
                protocols_df.drop_duplicates(subset=['gecko_id'], keep='first', inplace=True)

            protocols_df.set_index('gecko_id', inplace=True)
            self.metadata_map = protocols_df.to_dict('index')
            print(f"✅ CacheImporter: Created metadata map for {len(self.metadata_map)} assets from '{protocols_path.name}'.")

            # --- Lookup Health Check ---
            master_keys = {str(k).strip().lower() for k in self.master_dataset.keys()}
            metadata_keys = set(self.metadata_map.keys()) # Already cleaned and lowercased
            successful_matches = len(master_keys.intersection(metadata_keys))
            print(f"✅ Lookup Health Check: Found {successful_matches} / {len(master_keys)} matching assets between data and metadata.")
            if successful_matches == 0 and len(master_keys) > 0:
                print("!!! CRITICAL WARNING: Zero successful metadata matches. Check for systemic key mismatch (e.g., 'aave' vs 'aave-v2').")
            unmatched_keys = list(master_keys - metadata_keys)
            if unmatched_keys:
                print(f"  -> Example unmatched key from master_dataset: '{unmatched_keys[0]}'")

        except FileNotFoundError as e:
            print(f"!!! CRITICAL ERROR: A required cache file was not found: {e}")
            sys.exit(1) # Exit the program with an error code
        except Exception as e:
            print(f"!!! CRITICAL ERROR: Failed during CacheImporter initialization: {e}")
            sys.exit(1) # Exit the program with an error code

    def reconstruct_data_snapshot(self, snapshot_date: pd.Timestamp) -> tuple[pd.DataFrame, pd.DataFrame]:
        """
        Reconstructs the universe_df and dapp_master_df for a specific historical date.

        Args:
            snapshot_date (pd.Timestamp): The point-in-time date for the snapshot.

        Returns:
            tuple[pd.DataFrame, pd.DataFrame]: A tuple containing the (universe_df, dapp_master_df).
        """
        universe_data = []
        dapp_data = []

        # Define schemas to ensure empty DFs have correct columns
        universe_cols = ['id', 'symbol', 'name', 'current_price', 'market_cap']
        dapp_cols = ['gecko_id', 'slug', 'name', 'tvl', 'total_revenue_annualized']

        if not self.master_dataset:
            print("  -> CacheImporter: Master dataset is empty. Returning empty dataframes.")
            return pd.DataFrame(columns=universe_cols), pd.DataFrame(columns=dapp_cols)

        for gecko_id, data_df in self.master_dataset.items():
            if not isinstance(data_df.index, pd.DatetimeIndex):
                continue # Skip assets with invalid index

            # Find the latest data row on or before the requested snapshot_date
            closest_date = data_df.index.asof(snapshot_date)

            # If no data exists for that date or earlier, skip this asset
            if pd.isna(closest_date):
                continue

            row = data_df.loc[closest_date]

            # --- MODIFIED: Standardize key and get real symbol/name from metadata map ---
            clean_gecko_id = str(gecko_id).strip().lower()
            metadata = self.metadata_map.get(clean_gecko_id, {})
            symbol = metadata.get('symbol', 'N/A').upper()
            name = metadata.get('name', 'N/A')
            # print(f"  -> Processing {gecko_id}: Found Symbol '{symbol}'") 
            # --- Populate universe_df data ---
            price = row.get('price')
            market_cap = row.get('market_cap')
            
            if pd.notna(price) and pd.notna(market_cap):
                universe_data.append({
                    'id': gecko_id,
                    'symbol': symbol,
                    'name': name,
                    'current_price': price,
                    'market_cap': market_cap
                })

            # --- Populate dapp_master_df data ---
            tvl = row.get('tvl')

            if pd.notna(tvl):
                # Calculate placeholder revenue based on the old backtester's assumption
                annualized_revenue = tvl * 0.10
                dapp_data.append({
                    'gecko_id': gecko_id,
                    'slug': gecko_id, # Use gecko_id as a placeholder for slug
                    'name': name,
                    'tvl': tvl,
                    'total_revenue_annualized': annualized_revenue
                })

        if not universe_data and not dapp_data:
            print(f"  -> CacheImporter: No data found for any asset on or before {snapshot_date.date()}.")

        universe_df = pd.DataFrame(universe_data, columns=universe_cols)
        dapp_master_df = pd.DataFrame(dapp_data, columns=dapp_cols)

        return universe_df, dapp_master_df

    def get_asset_history(self, gecko_id: str) -> pd.DataFrame:
        """
        Retrieves the full historical data DataFrame for a single asset.

        Args:
            gecko_id (str): The gecko_id of the asset.

        Returns:
            pd.DataFrame: The historical data, or an empty DataFrame if not found.
        """
        # The master_dataset keys are the raw gecko_ids from the file
        # The lookup should use the raw key, not the cleaned one
        return self.master_dataset.get(gecko_id, pd.DataFrame())

    def get_asset_history(self, gecko_id: str) -> pd.DataFrame:
        """
        Retrieves the full historical data DataFrame for a single asset.

        Args:
            gecko_id (str): The gecko_id of the asset.

        Returns:
            pd.DataFrame: The historical data, or an empty DataFrame if not found.
        """
        # The master_dataset keys are the raw gecko_ids from the file
        # The lookup should use the raw key, not the cleaned one
        return self.master_dataset.get(gecko_id, pd.DataFrame())