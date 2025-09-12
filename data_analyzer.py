# data_analyzer.py

import requests
import pandas as pd
import pprint
import time
import config
import data_fetcher
import historian # Use the new historian for historical data
import cache_manager # Keep using this for point-in-time data
import json
from pathlib import Path
import argparse
from datetime import datetime, timedelta

# --- Define a directory and specific file for artifacts ---
ARTIFACTS_DIR = Path("run_artifacts")
TARGET_ALLOCATIONS_FILE = ARTIFACTS_DIR / "target_allocations.json"
GECKO_MAP_FILE = ARTIFACTS_DIR / "gecko_id_map.json"
ARTIFACTS_DIR.mkdir(exist_ok=True) # Ensure the directory exists


def calculate_tvl_growth(historical_tvl_df: pd.DataFrame, current_date: pd.Timestamp, days=90) -> float:
    """
    Calculates the TVL growth percentage over a specific period from a given historical DataFrame.
    This function is self-contained and does not perform any I/O.

    Args:
        historical_tvl_df (pd.DataFrame): DataFrame with a DatetimeIndex and a 'tvl' or 'total_tvl_usd' column.
        current_date (pd.Timestamp): The simulation's current "today."
        days (int): The number of days for the growth calculation.

    Returns:
        float or None: The calculated growth percentage, or None if not possible.
    """
    if historical_tvl_df is None or historical_tvl_df.empty:
        return None

    # Standardize column name
    tvl_col = 'tvl' if 'tvl' in historical_tvl_df.columns else 'total_tvl_usd'
    if tvl_col not in historical_tvl_df.columns:
        return None

    # Ensure the index is a DatetimeIndex
    if not isinstance(historical_tvl_df.index, pd.DatetimeIndex):
        if 'date' in historical_tvl_df.columns:
            historical_tvl_df['date'] = pd.to_datetime(historical_tvl_df['date'])
            historical_tvl_df = historical_tvl_df.set_index('date')
        else:
            # print("  -> WARNING: TVL history DataFrame must have a DatetimeIndex or a 'date' column.")
            return None

    # --- FIX: Ensure timezone consistency before comparison ---
    # Align current_date's timezone awareness to match the DataFrame's index
    # to prevent 'TypeError: Cannot compare tz-naive and tz-aware'. This typically
    # happens in a live run where current_date is tz-aware (from utcnow()) but
    # the historical data from the cache has a tz-naive index after JSON serialization.
    if historical_tvl_df.index.tz is not None:
        # Index is tz-aware. Make sure current_date is also aware and in the same timezone.
        if current_date.tz is None:
            # current_date is naive, localize it to the index's timezone.
            current_date = current_date.tz_localize(historical_tvl_df.index.tz)
        else:
            # current_date is aware, convert it to the index's timezone.
            current_date = current_date.tz_convert(historical_tvl_df.index.tz)
    elif current_date.tz is not None:
        # Index is tz-naive, but current_date is aware. Make current_date naive.
        current_date = current_date.tz_localize(None)

    end_date = current_date
    start_date = end_date - timedelta(days=days)

    # Use asof to find the latest available data on or before the target dates
    end_row_date = historical_tvl_df.index.asof(end_date)
    start_row_date = historical_tvl_df.index.asof(start_date)

    if pd.isna(end_row_date) or pd.isna(start_row_date):
        return None

    end_tvl = historical_tvl_df.loc[end_row_date, tvl_col]
    start_tvl = historical_tvl_df.loc[start_row_date, tvl_col]

    if start_tvl is None or end_tvl is None or start_tvl == 0:
        return None

    growth_pct = ((end_tvl - start_tvl) / start_tvl) * 100
    return growth_pct


def load_and_prepare_dapp_data():
    """
    Loads and prepares the DeFi Llama master DataFrame by combining protocol details,
    revenue data, and the gecko_id mapping. This function centralizes the logic for both
    live and backfill runs.

    Returns:
        pd.DataFrame: A DataFrame with 'gecko_id', 'symbol', 'tvl', 'mcap', 'total_revenue_annualized'
                      and other DeFi Llama data, ready to be merged with the CoinGecko universe.
                      Returns an empty DataFrame on failure.
    """
    try:
        # 1. Define file paths using centralized config
        details_path = config.PATH_TO_CACHE / "protocol_details.json"
        revenue_path = config.PATH_TO_CACHE / "dapp_revenue.json"
        protocols_pkl_path = config.PATH_TO_PROTOCOLS_PKL

        # 2. Load the protocol details and revenue from the cache JSON files
        print(f"  -> Loading DeFi Llama details from: {details_path}")
        with open(details_path, 'r') as f:
            protocols_data = json.load(f)
        dapp_details_df = pd.DataFrame(protocols_data)

        print(f"  -> Loading DeFi Llama revenue from: {revenue_path}")
        with open(revenue_path, 'r') as f:
            revenue_data = json.load(f)
        dapp_revenue_df = pd.DataFrame(revenue_data)

        # 3. Load the master protocol list which contains the gecko_id mapping
        print(f"  -> Loading protocol mapping from: {protocols_pkl_path}")
        protocols_master_df = pd.read_pickle(protocols_pkl_path)

        # 4. Merge details and revenue (mimicking live run)
        dapp_merged_df = pd.merge(
            dapp_details_df, dapp_revenue_df, on="slug", how="inner"
        )
        
        # 5. Merge to add gecko_id to the details DataFrame
        dapp_master_df = pd.merge(
            dapp_merged_df,
            protocols_master_df[['slug', 'gecko_id']],
            on='slug',
            how='left'
        )
        
        # --- FIX: Resolve column name collision from multiple 'gecko_id' sources ---
        # The merge above can create 'gecko_id_x' (from details) and 'gecko_id_y' (from the master mapping).
        # This happens if the cached protocol_details.json already contains a gecko_id.
        # We must unify them into a single 'gecko_id' column for downstream merges.
        if 'gecko_id_y' in dapp_master_df.columns:
            # Coalesce the two columns, prioritizing the one from the master mapping (_y).
            dapp_master_df['gecko_id'] = dapp_master_df['gecko_id_y'].fillna(dapp_master_df['gecko_id_x'])
            dapp_master_df.drop(columns=['gecko_id_x', 'gecko_id_y'], inplace=True)

        print(f"  -> Successfully loaded and prepared DeFi Llama master data with {len(dapp_master_df)} entries.")
        return dapp_master_df

    except FileNotFoundError as e:
        print(f"  -> CRITICAL ERROR: Could not load required data file. File not found: {e.filename}")
        print(f"  -> Please ensure cache files exist and config.py paths are correct.")
        return pd.DataFrame()
    except Exception as e:
        print(f"  -> CRITICAL ERROR: An unexpected error occurred while preparing DeFi Llama data: {e}")
        return pd.DataFrame()


def run_analysis_logic(universe_cache, dapp_master_df, incumbent_symbols, baskets_to_run=None, is_backfill=False, importer=None, current_date=None):
    """
    Runs the core asset selection, ranking, and weighting logic.
    This function is designed to be reusable by both live analysis and backfilling.

    Args:
        universe_cache (dict): A dictionary mapping category names to their universe DataFrames.
        dapp_master_df (pd.DataFrame): The master DataFrame of DApp data.
        incumbent_symbols (set): A set of symbols currently in the portfolio.
        baskets_to_run (list, optional): Specific baskets to process. If None, all are processed.
        is_backfill (bool): Flag to indicate if running in backfill mode, to handle missing historical data.
        importer (CacheImporter, optional): An instance of CacheImporter, required for backfills.
        current_date (pd.Timestamp, optional): The current simulation date, required for backfills.

    Returns:
        tuple[pd.DataFrame, pd.DataFrame]: A tuple of (final_agg, final_portfolio_allocations_with_ids).
    """
    newly_determined_allocations = pd.DataFrame()

    portfolios_to_process = config.PORTFOLIO_CONFIG
    if baskets_to_run:
        # Filter the main config dict to only include the baskets we want to run
        portfolios_to_process = {
            basket_name: basket_config
            for basket_name, basket_config in config.PORTFOLIO_CONFIG.items()
            if basket_name in baskets_to_run
        }
        # --- NEW: Add a check to ensure the requested baskets were found ---
        if not portfolios_to_process:
            print(f"\n!!! ERROR: None of the requested baskets {baskets_to_run} were found in PORTFOLIO_CONFIG.")
            print(f"    Available baskets are: {list(config.PORTFOLIO_CONFIG.keys())}")
            return pd.DataFrame(), pd.DataFrame()


    for basket_name, basket_config in portfolios_to_process.items():
        print(
            f"\n\n{'='*50}\nPROCESSING BASKET: {basket_name} (Weight: {basket_config['weight']:.0%})\n{'='*50}"
        )
        
        # This will hold all candidates for the 'pool' method,
        # or the final selections for the 'diversified' method.
        pooled_candidates = pd.DataFrame()
        selection_method = basket_config.get("selection_method", "pool")

        # The strategies can be a list (for 'pool') or a dict (for 'diversified')
        strategy_keys = basket_config["strategies"]
        iterator = (
            strategy_keys.items()
            if selection_method == "diversified"
            else strategy_keys
        )

        # --- NEW: Initialize a set to track selected assets within this basket ---
        if selection_method == "diversified":
            already_selected_ids = set()

        for item in iterator:
            if selection_method == "diversified":
                strategy_key, strategy_params = item
            else:  # pool method
                strategy_key = item

            strategy = config.STRATEGIES[strategy_key]
            print(f"\n--- Running Analysis for Strategy: {strategy['name']} ---")
            categories = strategy["coingecko_category"]
            
            universe_df = pd.DataFrame()
            if isinstance(categories, list):
                print(f"  -> Combining universes for {len(categories)} categories: {categories}")
                universe_parts = []
                for cat in categories:
                    cat_df = universe_cache.get(cat)
                    if cat_df is not None and not cat_df.empty:
                        universe_parts.append(cat_df)
                
                if universe_parts:
                    combined_df = pd.concat(universe_parts, ignore_index=True)
                    initial_count = len(combined_df)
                    universe_df = combined_df.drop_duplicates(subset=['id'], keep='first')
                    print(f"  -> Created combined universe with {len(universe_df)} unique assets (de-duplicated from {initial_count}).")
            else: # It's a single string category
                universe_df = universe_cache.get(categories)

            if universe_df is None or universe_df.empty:
                print(f"  -> WARNING: Universe for category/categories '{categories}' is empty or not found. Skipping strategy.")
                continue

            initial_count = len(universe_df)
            universe_df = universe_df[~universe_df["symbol"].isin(config.EXCLUDED_ASSETS)]
            if len(universe_df) < initial_count:
                print(
                    f"Applied exclusion list, removed {initial_count - len(universe_df)} assets."
                )
            ranked_candidates = pd.DataFrame()
            if strategy["type"] == "dapp_value":
                data_df = pd.merge(
                    universe_df,
                    dapp_master_df,
                    left_on="id",
                    right_on="gecko_id",
                    how="inner",
                    suffixes=("_cg", "_llama"),
                )
                survivors_slice = data_df[
                    (data_df["market_cap"] >= strategy["min_market_cap"])
                    & (data_df["tvl"] >= strategy["min_tvl"])
                    & (
                        data_df["total_revenue_annualized"]
                        >= strategy["min_annual_revenue"]
                    )
                ]
                if not survivors_slice.empty:
                    survivors = survivors_slice.copy()
                    survivors["ps_ratio"] = (
                        survivors["market_cap"] / survivors["total_revenue_annualized"]
                    )
                    survivors["revenue_per_tvl"] = (
                        survivors["total_revenue_annualized"] / survivors["tvl"]
                    )
                    ranked_candidates = survivors.sort_values(
                        by=strategy["ranking_metric"],
                        ascending=(strategy["ranking_metric"] == "ps_ratio"),
                    )
                    ranked_candidates["reason"] = ranked_candidates.apply(
                        lambda row: f"Selected by '{strategy['name']}' with {strategy['ranking_metric']}: {row[strategy['ranking_metric']]:.2f}",
                        axis=1,
                    )
            elif strategy["type"] == "momentum":
                ranking_metric = strategy["ranking_metric"]
                if ranking_metric in universe_df.columns:
                    survivors = universe_df.dropna(subset=[ranking_metric]).copy()

                    # --- BUG FIX: Filter for POSITIVE momentum before ranking ---
                    print(f"  -> Initial momentum candidates: {len(survivors)}")
                    positive_momentum_candidates = survivors[
                        survivors[ranking_metric] > 0
                    ]
                    print(
                        f"  -> Candidates with positive momentum (>0%): {len(positive_momentum_candidates)}"
                    )

                    ranked_candidates = positive_momentum_candidates.sort_values(
                        by=ranking_metric, ascending=False
                    )
                    ranked_candidates["reason"] = ranked_candidates.apply(
                        lambda row: f"Selected by '{strategy['name']}' with 30d Change: {row[ranking_metric]:.1f}%",
                        axis=1,
                    )
                else:
                    print(
                        f"  -> WARNING: Momentum metric '{ranking_metric}' not found."
                    )
                    ranked_candidates = pd.DataFrame()

            elif strategy["type"] == "tvl_growth":
                # Merge with dapp_master to get slugs if needed for live run, and gecko_id for backfill
                candidates = pd.merge(
                    universe_df,
                    dapp_master_df[['gecko_id', 'slug']],
                    left_on="id",
                    right_on="gecko_id",
                    how="inner",
                )
                
                growth_days = strategy.get('days_for_growth', 90)
                metric_name = strategy.get('ranking_metric', f'tvl_growth_{growth_days}d')
                print(f"  -> Calculating {growth_days}d TVL growth for {len(candidates)} candidates...")
                
                growth_scores = []
                for _, row in candidates.iterrows():
                    growth = None
                    if is_backfill:
                        if importer is None or current_date is None:
                            print("  -> CRITICAL: Importer or current_date not provided for backfill TVL growth calculation. Skipping.")
                            growth_scores.append(None)
                            continue
                        
                        # Get historical data from the cache importer
                        asset_history_df = importer.get_asset_history(row['id'])

                        # --- START: Temporary verbose logging for backfill audit ---
                        if row['id'] in ['aave', 'lido-dao', 'rocket-pool', 'pendle']:
                            if not asset_history_df.empty:
                                print(f"    [DEBUG] TVL History for {row.get('symbol', row['id'])} (ID: {row['id']}):")
                                # Print last 5 available data points to confirm data source
                                print(asset_history_df[['tvl']].tail().to_string())
                            else:
                                print(f"    [DEBUG] No TVL History found in cache for {row.get('symbol', row['id'])} (ID: {row['id']})")
                        # --- END: Temporary verbose logging ---

                        growth = calculate_tvl_growth(asset_history_df, current_date, days=growth_days)
                    else: # Live run
                        slug = row.get('slug')
                        if slug:
                            historical_tvl_df = historian.get_cached_historical_data(
                                cache_key=f"tvl_{slug}",
                                fetch_function=data_fetcher.fetch_historical_tvl,
                                protocol_slug=slug
                            )
                            # For a live run, the "current_date" is now.
                            growth = calculate_tvl_growth(historical_tvl_df, pd.Timestamp.utcnow(), days=growth_days)
                    
                    growth_scores.append(growth)

                candidates[metric_name] = growth_scores
                candidates.dropna(subset=[metric_name], inplace=True)
                if not candidates.empty:
                    ranked_candidates = candidates.sort_values(by=metric_name, ascending=False)
                    ranked_candidates["reason"] = ranked_candidates.apply(
                        lambda row: f"Selected by '{strategy['name']}' with {growth_days}d TVL Growth: {row[metric_name]:+.2f}%", axis=1
                    )
            elif strategy["type"] == "blended_factor":
                data_df = pd.merge(
                    universe_df,
                    dapp_master_df,
                    left_on="id",
                    right_on="gecko_id",
                    how="inner",
                    suffixes=("_cg", "_llama"),
                )
                survivors = data_df[
                    (data_df["market_cap"] >= strategy["min_market_cap"])
                    & (data_df["tvl"] >= strategy["min_tvl"])
                    & (
                        data_df["total_revenue_annualized"]
                        >= strategy["min_annual_revenue"]
                    )
                ].copy()
                if not survivors.empty:
                    survivors["ps_ratio"] = (
                        survivors["market_cap"] / survivors["total_revenue_annualized"]
                    )
                    survivors["revenue_per_tvl"] = (
                        survivors["total_revenue_annualized"] / survivors["tvl"]
                    )
                    score_limit = strategy["top_n_for_scoring"]
                    value_ranked = (
                        survivors.sort_values(by="ps_ratio", ascending=True)
                        .head(score_limit)
                        .copy()
                    )
                    value_ranked["score_value"] = range(len(value_ranked), 0, -1)
                    quality_ranked = (
                        survivors.sort_values(by="revenue_per_tvl", ascending=False)
                        .head(score_limit)
                        .copy()
                    )
                    quality_ranked["score_quality"] = range(len(quality_ranked), 0, -1)
                    survivors = pd.merge(
                        survivors,
                        value_ranked[["id", "score_value"]],
                        on="id",
                        how="left",
                    )
                    survivors = pd.merge(
                        survivors,
                        quality_ranked[["id", "score_quality"]],
                        on="id",
                        how="left",
                    )
                    survivors.fillna(0, inplace=True)
                    survivors["total_score"] = (
                        survivors["score_value"] + survivors["score_quality"]
                    )

                    # --- NEW: Apply incumbency bonus to reduce churn ---
                    incumbency_bonus_factor = 1.15  # 15% bonus
                    bonus_reasons = {}
                    if incumbent_symbols:
                        symbol_col = next((col for col in ["symbol_llama", "symbol_cg", "symbol"] if col in survivors.columns), None)
                        if symbol_col:
                            # Identify incumbents that have a score to be bonused
                            incumbent_mask = survivors[symbol_col].isin(incumbent_symbols) & (survivors['total_score'] > 0)
                            if incumbent_mask.any():
                                print(f"  -> Applying {incumbency_bonus_factor - 1:.0%} incumbency bonus to {incumbent_mask.sum()} asset(s) for '{strategy['name']}'.")
                                
                                # Store original scores before applying bonus for more informative reason string
                                original_scores = survivors.loc[incumbent_mask, 'total_score']
                                
                                # Apply bonus
                                survivors.loc[incumbent_mask, 'total_score'] *= incumbency_bonus_factor

                                # Create reason suffixes for the affected assets, using their index
                                for idx, original_score in original_scores.items():
                                    bonus_reasons[idx] = f" (from {original_score:.1f} + bonus)"

                    ranked_candidates = survivors.sort_values(
                        by="total_score", ascending=False
                    )
                    ranked_candidates["reason"] = ranked_candidates.apply(
                        lambda row: f"Selected by '{strategy['name']}' with Total Score: {row['total_score']:.1f}{bonus_reasons.get(row.name, '')}",
                        axis=1,
                    )
            elif strategy["type"] == "market_cap":
                survivors = universe_df[
                    universe_df["market_cap"] >= strategy["min_market_cap"]
                ].copy()
                
                # --- Conditional MC/FDV Ratio Filtering ---
                min_mc_fdv_ratio = strategy.get("min_mc_fdv_ratio", 0)
                if min_mc_fdv_ratio > 0:
                    # Check if we can perform the filter (live mode, or backfill with data)
                    if not is_backfill or 'fully_diluted_valuation' in survivors.columns:
                        if 'fully_diluted_valuation' in survivors.columns:
                            # Avoid division by zero or with NaN values
                            valid_fdv = survivors['fully_diluted_valuation'].fillna(0) > 0
                            survivors['mc_fdv_ratio'] = pd.NA # Default to NA
                            survivors.loc[valid_fdv, "mc_fdv_ratio"] = (
                                survivors.loc[valid_fdv, "market_cap"] / survivors.loc[valid_fdv, "fully_diluted_valuation"]
                            )
                            
                            initial_count = len(survivors)
                            # Filter out assets that don't meet the ratio, keeping ones where it couldn't be calculated (is NA)
                            survivors = survivors[
                                (survivors["mc_fdv_ratio"] >= min_mc_fdv_ratio) | (survivors["mc_fdv_ratio"].isna())
                            ]
                            print(f"  -> After MC/FDV filter (ratio >= {min_mc_fdv_ratio}), {len(survivors)} of {initial_count} assets remain.")
                        else:
                            print(f"  -> WARNING: 'fully_diluted_valuation' column not found. Skipping MC/FDV ratio filter for '{strategy['name']}'.")
                    else:
                        # This is the backfill case where the column is missing
                        print(f"  -> BACKFILL MODE: Skipping MC/FDV ratio filter for '{strategy['name']}' due to missing historical data.")

                ranked_candidates = survivors.sort_values(
                    by="market_cap", ascending=False
                )
                ranked_candidates["reason"] = ranked_candidates.apply(
                    lambda row: f"Selected by '{strategy['name']}' with MCap: ${row['market_cap']/1e6:.0f}M",
                    axis=1,
                )
            if not ranked_candidates.empty:
                # --- NEW: Assign normalized, universal rank-based strategy score ---
                # Score = (1 - (0-indexed rank / num_candidates)) * 100
                # This ensures the #1 pick from any strategy gets a score near 100,
                # creating a fair comparison in the 'pool' selection method.
                num_candidates = len(ranked_candidates)
                if num_candidates > 0:
                    ranks = range(num_candidates) # 0-indexed ranks
                    ranked_candidates['strategy_score'] = [(1 - (rank / num_candidates)) * 100 for rank in ranks]

                print(f"Found {len(ranked_candidates)} potential candidates.")

                # --- START: Temporary debug print for top 10 candidates ---
                print(f"  -> Top 10 candidates for '{strategy['name']}':")
                
                ranking_metric_col = None
                if strategy['type'] == 'blended_factor':
                    ranking_metric_col = 'total_score'
                elif strategy['type'] == 'market_cap':
                    ranking_metric_col = 'market_cap'
                elif 'ranking_metric' in strategy:
                    ranking_metric_col = strategy['ranking_metric']

                # Find best available name and symbol columns
                symbol_col = next((col for col in ["symbol_llama", "symbol_cg", "symbol"] if col in ranked_candidates.columns), None)
                name_col = next((col for col in ["name_llama", "name_cg", "name"] if col in ranked_candidates.columns), None)

                display_cols = []
                if symbol_col: display_cols.append(symbol_col)
                if name_col: display_cols.append(name_col)
                if ranking_metric_col and ranking_metric_col in ranked_candidates.columns:
                    display_cols.append(ranking_metric_col)
                if 'market_cap' in ranked_candidates.columns and 'market_cap' not in display_cols:
                    display_cols.append('market_cap')

                if display_cols:
                    print(ranked_candidates[display_cols].head(10).to_string(index=False, float_format='{:.2f}'.format))
                # --- END: Temporary debug print ---

                if selection_method == "diversified":
                    num_to_select = strategy_params.get("num_to_select", 0)
                    print(f"  -> Attempting to select top {num_to_select} for this strategy.")

                    # --- NEW: Filter out assets already selected in this basket ---
                    initial_candidate_count = len(ranked_candidates)
                    unseen_candidates = ranked_candidates[~ranked_candidates['id'].isin(already_selected_ids)]
                    if len(unseen_candidates) < initial_candidate_count:
                        print(f"  -> Filtering out {initial_candidate_count - len(unseen_candidates)} already-selected asset(s) from this strategy's candidates.")

                    top_for_strategy = unseen_candidates.head(num_to_select).copy()

                    # --- NEW: Update the set of selected IDs for the next strategy in the basket ---
                    if not top_for_strategy.empty:
                        newly_selected_ids = set(top_for_strategy['id'])
                        already_selected_ids.update(newly_selected_ids)
                        print(f"  -> Added {list(newly_selected_ids)} to this basket's selection pool.")

                    # --- NEW: Calculate and append score advantage over the next candidate ---
                    # We can only calculate a delta if there was a "next best" that wasn't selected.
                    # MODIFIED: Use the filtered 'unseen_candidates' for this calculation
                    if num_to_select > 0 and len(unseen_candidates) > num_to_select:
                        ranking_metric = None
                        if strategy['type'] == 'blended_factor':
                            ranking_metric = 'total_score'
                        elif strategy['type'] == 'market_cap':
                            ranking_metric = 'market_cap'
                        elif 'ranking_metric' in strategy:
                            ranking_metric = strategy['ranking_metric']

                        if ranking_metric and ranking_metric in unseen_candidates.columns:
                            last_selected_score = unseen_candidates.iloc[num_to_select - 1][ranking_metric]
                            first_unselected_score = unseen_candidates.iloc[num_to_select][ranking_metric]

                            # Determine if lower score is better (e.g., P/S ratio)
                            is_ascending = (strategy.get('type') == 'dapp_value' and strategy.get('ranking_metric') == 'ps_ratio')

                            score_delta = 0.0
                            # For ascending (lower is better), we calculate how much larger (worse) the next score is.
                            if is_ascending:
                                if abs(last_selected_score) > 1e-9:
                                    score_delta = (first_unselected_score - last_selected_score) / abs(last_selected_score)
                            # For descending (higher is better), we calculate how much larger our score is than the next.
                            else:
                                if abs(first_unselected_score) > 1e-9:
                                    score_delta = (last_selected_score - first_unselected_score) / abs(first_unselected_score)

                            if score_delta > 0:
                                score_delta_info = f" (better than next by {score_delta * 100:.1f}%)"
                                top_for_strategy['reason'] = top_for_strategy['reason'] + score_delta_info
                    # --- END NEW LOGIC ---

                    pooled_candidates = pd.concat([pooled_candidates, top_for_strategy])
                else:  # pool method
                    pooled_candidates = pd.concat([pooled_candidates, ranked_candidates])
            else:
                print("No candidates met the criteria for this strategy.")

        # --- SELECTION LOGIC AFTER PROCESSING ALL STRATEGIES FOR THE BASKET ---
        if not pooled_candidates.empty:
            if selection_method == "pool":
                print(f"\n--- Selecting Top {basket_config['num_to_select']} For {basket_name} from Pooled Candidates ---")

                # --- NEW: Rank-based scoring for 'pool' method ---
                print(f"  -> Aggregating scores for {len(pooled_candidates)} candidates from {len(pooled_candidates['id'].unique())} unique assets.")

                # Define aggregation rules. We want to sum scores and combine reasons.
                # For all other columns, we'll take the first value encountered
                # after sorting by market cap to get the most representative data.
                agg_rules = {
                    'strategy_score': 'sum',
                    'reason': lambda x: ' | '.join(x.unique())
                }
                
                # To get the most representative data for other columns, we first sort by market cap
                # so that 'first' in agg will pick the data from the highest market cap entry if an asset
                # appears in multiple universes (e.g., L1 and DeFi).
                sorted_for_agg = pooled_candidates.sort_values(by='market_cap', ascending=False)

                # Dynamically add other columns to the aggregation rules
                for col in sorted_for_agg.columns:
                    if col not in agg_rules and col != 'id':
                        agg_rules[col] = 'first'

                # Group by asset ID, sum scores, and aggregate other data
                scored_pool = sorted_for_agg.groupby('id').agg(agg_rules).reset_index()
                
                # Sort by the final aggregated score
                ranked_pool = scored_pool.sort_values(by='strategy_score', ascending=False)
                
                # Select the top N candidates
                unique_candidates = ranked_pool.head(basket_config["num_to_select"]).copy()

            else:  # diversified method
                print(f"\n--- Combining Selections For {basket_name} ---")
                # For diversified, we've already selected. Just remove potential duplicates.
                unique_candidates = (
                    pooled_candidates.sort_values(by="market_cap", ascending=False)
                    .drop_duplicates(subset=["id"])
                    .copy()
                )

            num_selected = len(unique_candidates)
            if num_selected > 0:
                print(f"\n--- Final Selection: {num_selected} Assets For {basket_name} ---")
                unique_candidates["basket"] = basket_name
                name_cols_preference = ["name_llama", "name_cg", "name"]
                symbol_cols_preference = ["symbol_llama", "symbol_cg", "symbol"]
                existing_name_cols = [
                    col for col in name_cols_preference if col in unique_candidates.columns
                ]
                existing_symbol_cols = [
                    col for col in symbol_cols_preference if col in unique_candidates.columns
                ]
                if existing_name_cols:
                    unique_candidates["final_name"] = (
                        unique_candidates[existing_name_cols].bfill(axis="columns").iloc[:, 0]
                    )
                else:
                    unique_candidates["final_name"] = "Unknown Name"
                if existing_symbol_cols:
                    unique_candidates["final_symbol"] = (
                        unique_candidates[existing_symbol_cols].bfill(axis="columns").iloc[:, 0]
                    )
                else:
                    unique_candidates["final_symbol"] = "UKN"

                print(unique_candidates[['final_name', 'final_symbol', 'market_cap']].to_string(header=["Name", "Symbol", "Market Cap"], index=False))

                newly_determined_allocations = pd.concat(
                    [newly_determined_allocations, unique_candidates]
                )
    
    print(f"\n\n{'='*60}\n           FINAL TARGET PORTFOLIO\n{'='*60}")

    if not newly_determined_allocations.empty:
        final_portfolio_allocations = newly_determined_allocations
        # --- NEW: More robust aggregation spec ---
        agg_spec = {
            "final_name": "first",
            "market_cap": "first", # Market cap should be consistent
            # Combine unique reasons and baskets for full transparency
            "basket": lambda x: ' / '.join(x.unique()),
            "reason": lambda x: ' | '.join(x.unique())
        }
        # For numeric metrics, use 'max' to prioritize a real value over NaN
        optional_cols = ["ps_ratio", "pf_ratio", "total_score"]
        for col in optional_cols:
            if col in final_portfolio_allocations.columns:
                agg_spec[col] = "max"
        
        final_agg = (
            final_portfolio_allocations.groupby("final_symbol")
            .agg(agg_spec)
            .reset_index()
        )
        
        # --- Correct weight calculation ---
        basket_counts = final_agg['basket'].value_counts().to_dict()
        def calculate_weight(row):
            basket_name = row['basket']
            # Handle combined baskets like 'LEGACY / SATELLITE'
            baskets_involved = basket_name.split(' / ')
            total_weight = 0
            for b_name in baskets_involved:
                 if b_name in config.PORTFOLIO_CONFIG:
                    basket_config = config.PORTFOLIO_CONFIG[b_name]
                    # This logic assumes equal slicing, need to handle assets in multiple baskets
                    # For now, let's just sum the individual weights for simplicity of display
                    num_in_basket = len(final_agg[final_agg['basket'].str.contains(b_name)])
                    total_weight += basket_config['weight'] / num_in_basket
            return total_weight

        final_agg['target_weight'] = final_agg.apply(calculate_weight, axis=1)
        # Final re-normalization to ensure it sums to 100% after complex assignments
        final_agg['target_weight'] /= final_agg['target_weight'].sum()
        final_agg = final_agg.sort_values(by="target_weight", ascending=False)


        display_cols = [
            col for col in ["final_name", "final_symbol", "market_cap", "ps_ratio", "pf_ratio", "total_score", "target_weight"]
            if col in final_agg.columns
        ]
        header_map = {
            "final_name": "Name", "final_symbol": "Symbol", "market_cap": "Market Cap",
            "ps_ratio": "P/S", "pf_ratio": "P/F", "total_score": "Score", "target_weight": "Target Weight",
        }
        headers = [header_map[col] for col in display_cols]
        print(
            final_agg[display_cols].to_string(
                header=headers, formatters={"target_weight": "{:.2%}".format}, index=False
            )
        )
        final_agg.rename(columns={"final_symbol": "symbol"}, inplace=True)

        # --- SAVE ARTIFACTS ---
        return final_agg, final_portfolio_allocations

    else:
        print("Could not determine any target allocations.")
        return pd.DataFrame(), pd.DataFrame()


# --- MAIN ANALYSIS FUNCTION ---
def determine_target_portfolio(baskets_to_run=None):
    """
    Orchestrates a LIVE analysis run by fetching fresh data, running the
    analysis logic, and saving the results.
    """
    print("=" * 50 + "\n      DETERMINING TARGET PORTFOLIO (LIVE RUN)\n" + "=" * 50)

    # --- Generate a unique run ID and archive initial configs ---
    run_id = f"analysis_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    print(f"Starting Analysis Run ID: {run_id}\n")
    historian.log_analysis_artifact(run_id, 'portfolio_config', config.PORTFOLIO_CONFIG)
    historian.log_analysis_artifact(run_id, 'strategies_config', config.STRATEGIES)
    print("-" * 50)

    # --- Load Incumbents and Existing Allocations for Partial Runs ---
    existing_allocations = pd.DataFrame()
    incumbent_symbols = set()
    previous_allocations_df = None

    if TARGET_ALLOCATIONS_FILE.exists():
        print(f"Loading previous state from {TARGET_ALLOCATIONS_FILE}...")
        previous_allocations_df = pd.read_json(TARGET_ALLOCATIONS_FILE)
        incumbent_symbols = set(previous_allocations_df['symbol'].unique())
        print(f"Found {len(incumbent_symbols)} incumbent assets to consider for bonus.")

    if baskets_to_run:
        print(f"Partial run requested for baskets: {', '.join(baskets_to_run)}")
        if previous_allocations_df is not None:
            # Filter out the baskets we are about to re-calculate
            existing_allocations = previous_allocations_df[~previous_allocations_df['basket'].isin(baskets_to_run)]
            print("Preserving allocations from other baskets.")
        else:
            print("Warning: No previous allocation file found to preserve. Will create a new one.")

    # --- Fetch Live Data ---
    print("\nFetching all required live datasets...")
    protocol_details_df = cache_manager.get_cached_data(
        "protocol_details.json", data_fetcher.get_protocol_details
    )
    dapp_revenue_df = cache_manager.get_cached_data(
        "dapp_revenue.json", data_fetcher.get_revenue_data
    )
    print("----------------------------------\n")
    if protocol_details_df.empty or dapp_revenue_df.empty:
        print("Could not fetch essential dApp data. Exiting.")
        return

    dapp_master_df = pd.merge(
        protocol_details_df, dapp_revenue_df, on="slug", how="inner"
    )
    historian.log_analysis_artifact(run_id, 'dapp_master_df', dapp_master_df)

    # --- NEW: Collect all unique categories to fetch ---
    all_categories_to_fetch = set()
    for strategy in config.STRATEGIES.values():
        categories = strategy.get("coingecko_category")
        if isinstance(categories, list):
            all_categories_to_fetch.update(categories)
        elif isinstance(categories, str):
            all_categories_to_fetch.add(categories)

    universe_cache = {}
    run_timestamp_str = datetime.now().strftime('%Y-%m-%d_%H%M%S') # For consistent file naming
    print(f"\nFetching universes for {len(all_categories_to_fetch)} unique categories...")
    # Sort for deterministic execution order
    for category in sorted(list(all_categories_to_fetch)):
        # --- NEW: Same-Day Parquet Cache Logic ---
        # 1. Look for existing archive files for this category
        archive_files = list(config.LIVE_UNIVERSE_ARCHIVE_DIR.glob(f"universe_{category}_*.parquet"))
        latest_file = None
        latest_timestamp = datetime.min

        if archive_files:
            for file_path in archive_files:
                try:
                    # Filename format: universe_{category}_{YYYY-MM-DD_HHMMSS}.parquet
                    parts = file_path.stem.rsplit('_', 2)
                    if len(parts) == 3:
                        timestamp_str = f"{parts[1]}_{parts[2]}"
                        file_timestamp = datetime.strptime(timestamp_str, '%Y-%m-%d_%H%M%S')
                        if file_timestamp > latest_timestamp:
                            latest_timestamp = file_timestamp
                            latest_file = file_path
                except (IndexError, ValueError):
                    print(f"  -> WARNING: Could not parse timestamp from malformed filename: {file_path.name}")
                    continue

        # 2. Check if a recent file was found and use it (CACHE HIT)
        if latest_file and latest_timestamp.date() == datetime.now().date():
            print(f"  -> CACHE HIT: Loading universe for '{category}' from local archive: {latest_file.name}")
            try:
                cached_df = pd.read_parquet(latest_file)
                universe_cache[category] = cached_df
                historian.log_analysis_artifact(run_id, f'raw_universe_df_{category}', cached_df)
                continue # Skip to the next category
            except Exception as e:
                print(f"  -> WARNING: Failed to read cached Parquet file '{latest_file.name}': {e}. Fetching from API.")
        elif latest_file:
            print(f"  -> CACHE STALE: Found archived '{category}' data from {latest_timestamp.date()}. Fetching fresh data...")

        # 3. If no recent cache, fetch from API and archive (CACHE MISS / STALE)
        raw_universe_df = data_fetcher.get_token_universe(category, 250)
        if not raw_universe_df.empty:
            try:
                config.LIVE_UNIVERSE_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
                archive_filename = f"universe_{category}_{run_timestamp_str}.parquet"
                archive_filepath = config.LIVE_UNIVERSE_ARCHIVE_DIR / archive_filename
                raw_universe_df.to_parquet(archive_filepath, engine='pyarrow')
                print(f"  -> Successfully archived raw universe to: {archive_filepath}")
            except Exception as e:
                print(f"!!! CRITICAL ERROR: Failed to archive raw universe data for category '{category}': {e}")

            historian.log_analysis_artifact(run_id, f'raw_universe_df_{category}', raw_universe_df)
            universe_cache[category] = raw_universe_df
            print("  -> Pausing for 8 seconds to avoid API rate limits...")
            time.sleep(8)
        else:
            print(f"  -> WARNING: Fetching data for '{category}' returned an empty DataFrame. Skipping.")

    # --- Run Core Logic ---
    newly_determined_agg, newly_determined_allocations_with_ids = run_analysis_logic(
        universe_cache, dapp_master_df, incumbent_symbols, baskets_to_run, is_backfill=False
    )

    # --- Combine and Save Final Results ---
    if not newly_determined_agg.empty:
        if not existing_allocations.empty:
            # For partial runs, combine preserved allocations with new ones
            final_agg = pd.concat([existing_allocations, newly_determined_agg]).drop_duplicates(subset=['symbol'], keep='last')
            final_agg['target_weight'] /= final_agg['target_weight'].sum() # Re-normalize
        else:
            final_agg = newly_determined_agg

        final_agg.to_json(TARGET_ALLOCATIONS_FILE, orient='records', indent=4)
        print(f"\nSuccessfully saved target allocations to: {TARGET_ALLOCATIONS_FILE}")

        # --- NEW: Archive the final output for backtesting ---
        historian.log_analysis_artifact(run_id, 'final_target_allocations', final_agg)

        id_map_df = newly_determined_allocations_with_ids[['final_symbol', 'id']].dropna().drop_duplicates('final_symbol')
        gecko_id_map = pd.Series(id_map_df.id.values, index=id_map_df.final_symbol).to_dict()
        
        if GECKO_MAP_FILE.exists():
            with open(GECKO_MAP_FILE, 'r') as f:
                existing_map = json.load(f)
            existing_map.update(gecko_id_map)
            gecko_id_map = existing_map

        with open(GECKO_MAP_FILE, 'w') as f:
            json.dump(gecko_id_map, f, indent=4)
        print(f"Successfully saved/updated Gecko ID map to: {GECKO_MAP_FILE}")

    else:
        print("No new assets selected. No new allocation file was generated.")
    print(f"{'='*60}\n")
    
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Quantfolio Data Analyzer: Determines and saves the target portfolio.")
    parser.add_argument(
        '--baskets',
        nargs='+',
        help='Specify one or more basket names to run (e.g., CORE_INDEX SATELLITE_MOMENTUM). If not provided, all baskets will be run.'
    )
    args = parser.parse_args()
    determine_target_portfolio(baskets_to_run=args.baskets)
    