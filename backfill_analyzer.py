import argparse
import pandas as pd
from datetime import datetime
import os
import glob

# --- Local Imports ---
import data_analyzer
import historian
from config import PORTFOLIO_CONFIG, STRATEGIES

# --- Configuration ---
# Construct a path relative to this script's location to avoid CWD issues.
SCRIPT_DIR = os.path.dirname(os.path.realpath(__file__))
PATH_TO_PARQUET_ARCHIVES = os.path.join(SCRIPT_DIR, "data", "archive", "live_universe")

def load_snapshot_from_archive(target_date):
    """
    Finds and loads ALL universe snapshots for a given date from the Parquet archives,
    then combines and de-duplicates them to create a complete universe.

    Args:
        target_date (datetime): The date to load data for.

    Returns:
        pd.DataFrame or None: The loaded and assembled DataFrame, or None if no files are found.
    """
    date_str = target_date.strftime('%Y-%m-%d')
    search_pattern = os.path.join(PATH_TO_PARQUET_ARCHIVES, f"universe_*_{date_str}_*.parquet")
    
    archive_files = glob.glob(search_pattern)
    
    if not archive_files:
        print(f"  -> WARNING: No archive file found for {date_str}. Skipping day.")
        return None
        
    all_universe_parts = []
    print(f"  -> Found {len(archive_files)} archive files for {date_str}.")

    for file_path in sorted(archive_files): # Sort for deterministic loading order
        try:
            df_part = pd.read_parquet(file_path)
            all_universe_parts.append(df_part)
            print(f"    - Loaded {os.path.basename(file_path)} ({len(df_part)} assets)")
        except Exception as e:
            print(f"  -> ERROR: Failed to read Parquet file '{file_path}': {e}. Skipping this file.")
            continue

    if not all_universe_parts:
        print(f"  -> ERROR: All found archive files for {date_str} failed to load. Skipping day.")
        return None

    # Concatenate and de-duplicate to create the final universe
    raw_universe_df = pd.concat(all_universe_parts, ignore_index=True)

    # IMPORTANT: The same asset might appear in multiple categories.
    # Use the unique CoinGecko 'id' to remove duplicates.
    initial_count = len(raw_universe_df)
    raw_universe_df.drop_duplicates(subset=['id'], inplace=True, keep='first')
    final_count = len(raw_universe_df)
    print(f"  -> Assembled final universe with {final_count} unique assets (de-duplicated from {initial_count}).")

    return raw_universe_df

def run_backfill(start_date_str, end_date_str):
    """
    Orchestrates the backfilling process for a given date range using high-fidelity Parquet archives.
    """
    print("=" * 50 + "\n      INITIALIZING BACKFILL ANALYZER (PARQUET MODE)\n" + "=" * 50)

    # 2. Generate Date Range
    try:
        date_range = pd.date_range(start=start_date_str, end=end_date_str, freq='D')
    except ValueError as e:
        print(f"ERROR: Invalid date format. Please use YYYY-MM-DD. Details: {e}")
        return

    print(f"Preparing to backfill from Parquet archives for {len(date_range)} days from {start_date_str} to {end_date_str}.\n")

    # 3. Backfilling Loop
    previous_day_symbols = set()
    successful_runs = 0
    for current_date in date_range:
        date_str = current_date.strftime('%Y-%m-%d')
        run_id = f"backfill_{date_str}"
        print(f"--- Processing: {date_str} (Run ID: {run_id}) ---")

        # Idempotency Check
        if historian.check_run_exists(run_id):
            print("  -> SKIPPING: Artifacts for this date already exist in the historian.")
            # We still need to load the result to inform the next day's incumbency bonus
            try:
                artifacts = historian.get_artifacts_for_run(run_id, 'final_target_allocations')
                if artifacts:
                    final_agg = list(artifacts.values())[0]
                    previous_day_symbols = set(final_agg['symbol'])
            except Exception as e:
                print(f"  -> WARNING: Could not load previous run to set incumbents: {e}")
            continue

        # Get historical data snapshot from the Parquet archive
        universe_df = load_snapshot_from_archive(current_date)

        if universe_df is None or universe_df.empty:
            previous_day_symbols = set() # Reset incumbents if there's a data gap
            continue

        # --- NEW: Load DeFi Llama data using the centralized function ---
        # This ensures the inputs to the analysis logic are identical to a live run.
        dapp_master_df = data_analyzer.load_and_prepare_dapp_data()
        if dapp_master_df.empty:
            print("  -> SKIPPING: Failed to load required DeFi Llama data.")
            previous_day_symbols = set()
            continue
        
        # Create the universe_cache map required by the analysis logic
        # --- NEW: Correctly build universe_cache to handle list categories ---
        all_categories = set()
        for strategy in STRATEGIES.values():
            cats = strategy.get("coingecko_category")
            if isinstance(cats, list):
                all_categories.update(cats)
            elif isinstance(cats, str):
                all_categories.add(cats)
        
        # For backfilling, we use the same broad universe for all categories,
        # as load_snapshot_from_archive already combines all archived files for the day.
        universe_cache = {category: universe_df for category in all_categories}
        
        # --- DEBUGGING PRINTS ---
        print("\n--- DEBUG INFO ---")
        print(f"Columns in universe_df (from load_snapshot_from_archive): {universe_df.columns.tolist()}")
        print(f"Columns in dapp_master_df (from load_and_prepare_dapp_data): {dapp_master_df.columns.tolist()}")
        print(f"Is 'gecko_id' in dapp_master_df columns? {'gecko_id' in dapp_master_df.columns}")
        if 'gecko_id' in dapp_master_df.columns:
            print(f"Sample of dapp_master_df['gecko_id']:\n{dapp_master_df['gecko_id'].head(3)}")
        print("--- END DEBUG INFO ---\n")
        
        # Run the core analysis logic with the historical data
        final_agg, _ = data_analyzer.run_analysis_logic(
            universe_cache,
            dapp_master_df,
            previous_day_symbols,
            is_backfill=False,  # AC #4: Run in "Live-Equivalent" mode
            importer=None,      # Legacy code removed
            current_date=current_date
        )

        # Save artifacts to the historian
        if not final_agg.empty:
            print(f"  -> Analysis complete. Found {len(final_agg)} assets for target portfolio.")
            historian.log_analysis_artifact(run_id, 'raw_universe_df', universe_df, artifact_date=current_date)
            historian.log_analysis_artifact(run_id, 'final_target_allocations', final_agg, artifact_date=current_date)
            historian.log_analysis_artifact(run_id, 'portfolio_config', PORTFOLIO_CONFIG, artifact_date=current_date)
            historian.log_analysis_artifact(run_id, 'strategies_config', STRATEGIES, artifact_date=current_date)
            
            # Update state for the next day's incumbency bonus
            previous_day_symbols = set(final_agg['symbol'])
            successful_runs += 1
        else:
            print("  -> Analysis complete. No assets selected.")
            previous_day_symbols = set()

    print("\n" + "=" * 50 + "\n      BACKFILL COMPLETE\n" + "=" * 50)
    print(f"Successfully backfilled and saved artifacts for {successful_runs} days between {start_date_str} and {end_date_str}.")

def main():
    parser = argparse.ArgumentParser(description="A script to backfill historical analysis artifacts using high-fidelity Parquet archives.")
    parser.add_argument('--start', required=True, help='Start date for the backfill in YYYY-MM-DD format.')
    parser.add_argument('--end', required=True, help='End date for the backfill in YYYY-MM-DD format.')
    args = parser.parse_args()
    
    run_backfill(args.start, args.end)

if __name__ == "__main__":
    main()