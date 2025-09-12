import os
from pathlib import Path

# --- CORE PROJECT CONFIGURATION ---
PROJECT_ROOT = Path(__file__).parent.resolve()
PATH_TO_CACHE = PROJECT_ROOT / "cache"
PATH_TO_PROTOCOLS_PKL = PROJECT_ROOT / "all_protocols.pkl"
LIVE_UNIVERSE_ARCHIVE_DIR = Path("data/archive/live_universe/")
PATH_TO_CACHE.mkdir(exist_ok=True)

# --- API & RUNTIME CONFIGURATION ---
KUCOIN_API_KEY = os.getenv('KUCOIN_API_KEY')
KUCOIN_API_SECRET = os.getenv('KUCOIN_API_SECRET')
KUCOIN_API_PASSPHRASE = os.getenv('KUCOIN_API_PASSPHRASE')
HISTORICAL_DATA_CACHE_EXPIRY_DAYS = 30
REBALANCE_THRESHOLD_USD = 5.0

# --- GLOBAL ASSET EXCLUSION LIST ---
EXCLUDED_ASSETS = [
    'FLOKI', 'SHIB', 'PEPE',  # Memecoins
    'STETH', 'WSTETH', 'CBETH',  # Staked ETH derivatives
    'USDC', 'USDT', 'DAI', 'ETH', 'BNB'  # Stablecoins & Base Assets
]

# ==============================================================================
# --- STRATEGY DEFINITIONS ---
# This is the "cookbook" of all available investment strategies. The Portfolio
# Configuration section below will pick and choose from these recipes.
# ==============================================================================

STRATEGIES = {
    # --- A) CORE BASKET STRATEGIES (Sector Leaders) ---
    # These are simple, robust strategies designed to select the "best" single
    # representative for a given Tier 1 sector.

    'L1_LEADERS': {
        'name': 'L1 Sector Leaders (MC/FDV)',
        'type': 'market_cap',
        'coingecko_category': 'layer-1',
        'ranking_metric': 'market_cap',
        'min_market_cap': 500_000_000,
        'min_mc_fdv_ratio': 0.25,
    },
    'GAMING_LEADERS': {
        'name': 'Gaming Sector Leaders (MC/FDV)',
        'type': 'market_cap',
        'coingecko_category': 'gaming',
        'ranking_metric': 'market_cap',
        'min_market_cap': 100_000_000,
        'min_mc_fdv_ratio': 0.3,
    },
    'AI_LEADERS': {
        'name': 'AI Sector Leaders (MC/FDV)',
        'type': 'market_cap',
        'coingecko_category': 'artificial-intelligence',
        'ranking_metric': 'market_cap',
        'min_market_cap': 100_000_000,
        'min_mc_fdv_ratio': 0.3,
    },
    'DEPIN_LEADERS': {
        'name': 'DePIN Sector Leaders (MC/FDV)',
        'type': 'market_cap',
        'coingecko_category': 'depin',
        'ranking_metric': 'market_cap',
        'min_market_cap': 100_000_000,
        'min_mc_fdv_ratio': 0.3,
    },
    # INTEGRATED: We use the more sophisticated blended factor strategy for DeFi
    # instead of a simple market cap filter. This leverages our superior data.
    'CORE_BLENDED_DEFI': {
        'name': 'Core Blended Factor (DeFi)',
        'type': 'blended_factor',
        'coingecko_category': 'decentralized-finance-defi',
        'min_market_cap': 80_000_000,
        'min_tvl': 50_000_000,
        'min_annual_revenue': 5_000_000,
        'top_n_for_scoring': 20,
    },

    # --- B) SATELLITE BASKET STRATEGIES (Alpha & Thematics) ---
    # These are more aggressive or thematic strategies designed to capture growth.

    # NEW: Cross-Sector Momentum Strategy. By defining the category as a LIST,
    # the analyzer will pool assets from all these sectors before ranking.
    'CROSS_SECTOR_MOMENTUM_30D': {
        'name': 'Cross-Sector 30-Day Price Momentum',
        'type': 'momentum',
        'coingecko_category': [
            'layer-1',
            'decentralized-finance-defi',
            'artificial-intelligence',
            'gaming',
            'depin',
            'oracle',
            'real-world-assets-rwa'
        ],
        'ranking_metric': 'price_change_percentage_30d_in_currency',
        'min_market_cap': 50_000_000
    },

    'TVL_GROWTH_90D': {
        'name': '90-Day TVL Growth Momentum',
        'type': 'tvl_growth',
        'coingecko_category': 'decentralized-finance-defi',
        'min_market_cap': 50_000_000, # Consider optimizing this next
        'min_tvl': 25_000_000,
        'days_for_growth': 90, # Consider optimizing this next
        'ranking_metric': 'tvl_growth_pct'
    },
    # PRESERVED: Your high-alpha DeFi value strategy. Perfect for the satellite basket.
    'DEFI_EMERGING_GROWTH': {
        'name': 'DeFi Emerging Growth (Value)',
        'type': 'dapp_value',
        'coingecko_category': 'decentralized-finance-defi',
        'ranking_metric': 'ps_ratio',
        'min_market_cap': 20_000_000,
        'min_tvl': 10_000_000,
        'min_annual_revenue': 1_000_000,
    },
    # PRESERVED: Your high-quality DeFi compounder strategy. Also a satellite theme.
    'DEFI_QUALITY_COMPOUNDERS': {
        'name': 'DeFi Quality Compounders (Efficiency)',
        'type': 'dapp_value',
        'coingecko_category': 'decentralized-finance-defi',
        'ranking_metric': 'revenue_per_tvl',
        'min_market_cap': 80_000_000,
        'min_tvl': 50_000_000,
        'min_annual_revenue': 5_000_000,
    },
    # NEW: A simple leader-based strategy for a promising Tier 2 narrative.
    'ORACLE_LEADERS': {
        'name': 'Oracle Sector Leaders (MC/FDV)',
        'type': 'market_cap',
        'coingecko_category': 'oracle',
        'ranking_metric': 'market_cap',
        'min_market_cap': 50_000_000,
        'min_mc_fdv_ratio': 0.20,
    },
}

# ==============================================================================
# --- PORTFOLIO CONSTRUCTION ---
# This section defines the final portfolio structure by combining the
# strategies defined above into weighted baskets.
# ==============================================================================

PORTFOLIO_CONFIG = {
    # --- BASKET 1: THE CORE ---
    # Goal: Hold the single "best" asset from each major, high-conviction sector.
    # This provides diversified, stable exposure to the market's key pillars.
    'CORE_SECTOR_EXPOSURE': {
        'weight': 0.60,
        'selection_method': 'diversified',  # Selects the top N from EACH strategy below.
        'strategies': {
            # Each line ensures we get exactly one leader from that sector.
            'L1_LEADERS': {'num_to_select': 1},
            'CORE_BLENDED_DEFI': {'num_to_select': 1}, # Using our smart DeFi selector
            'GAMING_LEADERS': {'num_to_select': 1},
            'AI_LEADERS': {'num_to_select': 1},
            'DEPIN_LEADERS': {'num_to_select': 1},
            'ORACLE_LEADERS'  : {'num_to_select': 1},
        }
    },

    # --- BASKET 2: THE SATELLITES ---
    # Goal: Capture upside from high-growth themes and alpha-seeking strategies.
    # This is the more aggressive, opportunistic part of the portfolio.
    'SATELLITE_ALPHA_STRATEGIES': {
        'weight': 0.40,
        'selection_method': 'pool', # Pools all candidates and picks the best N overall.
        'num_to_select': 5,         # Total number of assets to hold in this basket.
        'strategies': [
            # The list of strategies that will contribute candidates to the pool.
            'CROSS_SECTOR_MOMENTUM_30D', # Broad market momentum
            'DEFI_EMERGING_GROWTH',      # High-risk, high-reward DeFi value plays
            'DEFI_QUALITY_COMPOUNDERS',  # Risk-adjusted DeFi compounders
            'TVL_GROWTH_90D',            # Emerging DeFi protocols with strong TVL growth
        ]
    }
}

