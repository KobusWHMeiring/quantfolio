import pickle
with open('master_dataset.pkl', 'rb') as f:
    data = pickle.load(f)
# Get one asset's data to check its columns
one_asset_df = next(iter(data.values()))
print(one_asset_df.columns)