# data_analyzer.py

import requests
import pandas as pd
import pprint
import time
from config import STRATEGIES, PORTFOLIO_CONFIG, EXCLUDED_ASSETS
import data_fetcher
import historian # Use the new historian for historical data
import cache_manager # Keep using this for point-in-time data
import json
from pathlib import Path
import argparse
from datetime import timedelta

# --- Define a directory and specific file for artifacts ---
ARTIFACTS_DIR = Path("run_artifacts")
TARGET_ALLOCATIONS_FILE = ARTIFACTS_DIR / "target_allocations.json"
GECKO_MAP_FILE = ARTIFACTS_DIR / "gecko_id_map.json"
ARTIFACTS_DIR.mkdir(exist_ok=True) # Ensure the directory exists


def calculate_tvl_growth(protocol_slug, days=90):
    """
    Fetches historical TVL for a protocol and calculates the growth over a specific period.
    Uses the historian caching mechanism.
    """
    cache_key = f"tvl_{protocol_slug}"
    tvl_df = historian.get_cached_historical_data(cache_key, data_fetcher.fetch_historical_tvl, protocol_slug)

    if tvl_df.empty or len(tvl_df) < days / 2: # Need a reasonable amount of data
        return None

    tvl_df = tvl_df.sort_values('date').reset_index(drop=True)
    latest_record = tvl_df.iloc[-1]
    period_ago_date = latest_record['date'] - timedelta(days=days)

    past_records = tvl_df[tvl_df['date'] <= period_ago_date]
    if past_records.empty:
        return None

    past_record = past_records.iloc[-1]
    past_tvl = past_record['total_tvl_usd']
    latest_tvl = latest_record['total_tvl_usd']

    if past_tvl == 0:
        return float('inf') if latest_tvl > 0 else 0.0

    growth_pct = ((latest_tvl - past_tvl) / past_tvl) * 100
    return growth_pct


# --- MAIN ANALYSIS FUNCTION ---
def determine_target_portfolio(baskets_to_run=None):
    """
    Determines the target portfolio. If baskets_to_run is specified,
    it performs a partial update, merging new results with the existing plan.
    """
    print("=" * 50 + "\n      DETERMINING TARGET PORTFOLIO\n" + "=" * 50)

    existing_allocations = pd.DataFrame()
    if baskets_to_run:
        print(f"Partial run requested for baskets: {', '.join(baskets_to_run)}")
        if TARGET_ALLOCATIONS_FILE.exists():
            print(f"Loading previous state from {TARGET_ALLOCATIONS_FILE}...")
            existing_allocations = pd.read_json(TARGET_ALLOCATIONS_FILE)
            # Filter out the baskets we are about to re-calculate
            existing_allocations = existing_allocations[~existing_allocations['basket'].isin(baskets_to_run)]
            print("Preserving allocations from other baskets.")
        else:
            print("No previous allocation file found. Will create a new one.")

    print("\nFetching all required datasets...")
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
    newly_determined_allocations = pd.DataFrame()
    universe_cache = {}

    portfolios_to_process = PORTFOLIO_CONFIG
    if baskets_to_run:
        portfolios_to_process = {
            key: value
            for key, value in PORTFOLIO_CONFIG.items()
            if key in baskets_to_run
        }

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

        for item in iterator:
            if selection_method == "diversified":
                strategy_key, strategy_params = item
            else:  # pool method
                strategy_key = item

            strategy = STRATEGIES[strategy_key]
            print(f"\n--- Running Analysis for Strategy: {strategy['name']} ---")
            category = strategy["coingecko_category"]
            if category not in universe_cache:
                universe_cache[category] = data_fetcher.get_token_universe(
                    category, 250
                )
                time.sleep(2)
            universe_df = universe_cache[category]
            if universe_df.empty:
                continue
            initial_count = len(universe_df)
            universe_df = universe_df[~universe_df["symbol"].isin(EXCLUDED_ASSETS)]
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
                    ranked_candidates['strategy_score'] = range(len(ranked_candidates), 0, -1)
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
                ].copy()

                if not survivors.empty:
                    growth_days = strategy['days_for_growth']
                    metric_name = strategy['ranking_metric']
                    print(f"  -> Calculating {growth_days}d TVL growth for {len(survivors)} candidates (this may take a moment)...")
                    
                    # This is the core logic: apply our new function to each candidate
                    survivors[metric_name] = survivors['slug'].apply(lambda slug: calculate_tvl_growth(slug, days=growth_days))
                    
                    survivors.dropna(subset=[metric_name], inplace=True)
                    ranked_candidates = survivors.sort_values(by=metric_name, ascending=False)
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
                    ranked_candidates = survivors.sort_values(
                        by="total_score", ascending=False
                    )
                    ranked_candidates["reason"] = ranked_candidates.apply(
                        lambda row: f"Selected by '{strategy['name']}' with Total Score: {row['total_score']:.1f}",
                        axis=1,
                    )
            elif strategy["type"] == "market_cap":
                survivors = universe_df[
                    universe_df["market_cap"] >= strategy["min_market_cap"]
                ].copy()
                if "min_mc_fdv_ratio" in strategy:
                    survivors["mc_fdv_ratio"] = (
                        survivors["market_cap"] / survivors["fully_diluted_valuation"]
                    )
                    survivors = survivors[
                        survivors["mc_fdv_ratio"] >= strategy["min_mc_fdv_ratio"]
                    ]
                ranked_candidates = survivors.sort_values(
                    by="market_cap", ascending=False
                )
                ranked_candidates["reason"] = ranked_candidates.apply(
                    lambda row: f"Selected by '{strategy['name']}' with MCap: ${row['market_cap']/1e6:.0f}M",
                    axis=1,
                )
            if not ranked_candidates.empty:
                print(f"Found {len(ranked_candidates)} potential candidates.")
                if selection_method == "diversified":
                    num_to_select = strategy_params.get("num_to_select", 0)
                    print(f"  -> Selecting top {num_to_select} for this strategy.")
                    top_for_strategy = ranked_candidates.head(num_to_select)
                    pooled_candidates = pd.concat([pooled_candidates, top_for_strategy])
                else:  # pool method
                    pooled_candidates = pd.concat([pooled_candidates, ranked_candidates])
            else:
                print("No candidates met the criteria for this strategy.")

        # --- SELECTION LOGIC AFTER PROCESSING ALL STRATEGIES FOR THE BASKET ---
        if not pooled_candidates.empty:
            if selection_method == "pool":
                print(f"\n--- Selecting Top {basket_config['num_to_select']} For {basket_name} from Pooled Candidates ---")
                # Original logic: sort all, then pick top N from the combined pool
                unique_candidates = (
                    pooled_candidates.sort_values(by="market_cap", ascending=False)
                    .drop_duplicates(subset=["id"])
                    .head(basket_config["num_to_select"])
                    .copy()
                )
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
    
    # --- COMBINE AND AGGREGATE ---
    if not existing_allocations.empty:
        existing_allocations.rename(columns={'symbol': 'final_symbol'}, inplace=True)
    
    final_portfolio_allocations = pd.concat([existing_allocations, newly_determined_allocations])

    print(f"\n\n{'='*60}\n           FINAL TARGET PORTFOLIO\n{'='*60}")

    if not final_portfolio_allocations.empty:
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
                 if b_name in PORTFOLIO_CONFIG:
                    basket_config = PORTFOLIO_CONFIG[b_name]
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
        final_agg.to_json(TARGET_ALLOCATIONS_FILE, orient='records', indent=4)
        print(f"\nSuccessfully saved target allocations to: {TARGET_ALLOCATIONS_FILE}")

        id_map_df = final_portfolio_allocations[['final_symbol', 'id']].dropna().drop_duplicates('final_symbol')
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
        print("Could not determine any target allocations.")
    print(f"{'='*60}\n")
    return

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Quantfolio Data Analyzer: Determines and saves the target portfolio.")
    parser.add_argument(
        '--baskets',
        nargs='+',
        help='Specify one or more basket names to run (e.g., CORE_INDEX SATELLITE_MOMENTUM). If not provided, all baskets will be run.'
    )
    args = parser.parse_args()
    determine_target_portfolio(baskets_to_run=args.baskets)
    