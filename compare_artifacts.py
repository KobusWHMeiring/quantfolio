import pandas as pd
import historian

def load_and_consolidate_artifacts(run_id, artifact_pattern):
    """Helper to load artifacts and consolidate them into a single DataFrame if needed."""
    artifacts = historian.get_artifacts_for_run(run_id, artifact_pattern)
    if not artifacts:
        return pd.DataFrame()
    
    if len(artifacts) == 1:
        return list(artifacts.values())[0]
    else:
        # For multiple universe files, combine them
        return pd.concat(artifacts.values(), ignore_index=True).drop_duplicates(subset=['symbol'])

def compare_dataframes(df_before, df_after, name):
    """Prints a comparison of two DataFrames."""
    print("\n" + "="*20 + f" {name} Comparison " + "="*20)
    
    # --- Shape Comparison ---
    print("\n--- Shape (Rows, Columns) ---")
    print(f"Before: {df_before.shape}")
    print(f"After:  {df_after.shape}")

    # --- Column Comparison ---
    print("\n--- Column Differences ---")
    cols_before = set(df_before.columns)
    cols_after = set(df_after.columns)

    added_cols = cols_after - cols_before
    removed_cols = cols_before - cols_after

    if added_cols:
        print(f"Columns ADDED in 'After' run: {sorted(list(added_cols))}")
    if removed_cols:
        print(f"Columns REMOVED in 'After' run (present in 'Before'): {sorted(list(removed_cols))}")
    if not added_cols and not removed_cols:
        print("No column differences found.")

    # --- Data Completeness for Key Columns ---
    print("\n--- Data Completeness (Null Value Count) ---")
    key_cols = ['price_change_percentage_30d_in_currency', 'fully_diluted_valuation']
    
    print("\n'Before' Run Nulls:")
    for col in key_cols:
        if col in df_before.columns:
            null_count = df_before[col].isnull().sum()
            print(f"  - {col}: {null_count} nulls")
        else:
            print(f"  - {col}: Column not present")

    print("\n'After' Run Nulls:")
    for col in key_cols:
        if col in df_after.columns:
            null_count = df_after[col].isnull().sum()
            print(f"  - {col}: {null_count} nulls")
        else:
            print(f"  - {col}: Column not present")

def main():
    run_id_before = 'backfill_2025-09-03'
    run_id_after = 'analysis_20250903_175244'

    print(f"Comparing artifacts for runs:\n  - Before: {run_id_before}\n  - After:  {run_id_after}")

    # 1. Load and Compare Target Allocations
    targets_before = load_and_consolidate_artifacts(run_id_before, 'final_target_allocations')
    targets_after = load_and_consolidate_artifacts(run_id_after, 'final_target_allocations')

    print("\n" + "="*20 + " Final Target Allocations " + "="*20)
    print("\n--- Portfolio 'Before' ---")
    if not targets_before.empty:
        print(targets_before[['symbol', 'basket', 'target_weight']].to_string(index=False))
    else:
        print("No target allocation artifact found.")

    print("\n--- Portfolio 'After' ---")
    if not targets_after.empty:
        print(targets_after[['symbol', 'basket', 'target_weight']].to_string(index=False))
    else:
        print("No target allocation artifact found.")

    # 2. Load and Compare Raw Universe Data
    universe_before = load_and_consolidate_artifacts(run_id_before, 'raw_universe_df%')
    universe_after = load_and_consolidate_artifacts(run_id_after, 'raw_universe_df%')

    if not universe_before.empty and not universe_after.empty:
        compare_dataframes(universe_before, universe_after, "Raw Universe")
    else:
        print("\nCould not load universe data for one or both runs. Skipping comparison.")

    print("\n" + "="*60)

if __name__ == "__main__":
    main()