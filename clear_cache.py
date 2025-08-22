import sqlite3
import os

DB_FILE = "quantfolio_history.db"

def clear_historical_cache():
    """
    Connects to the database and safely clears only the historical_data_cache table,
    leaving other tables like trades and portfolio_snapshots intact.
    """
    if not os.path.exists(DB_FILE):
        print(f"Database file '{DB_FILE}' not found. Nothing to clear.")
        return

    try:
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()

        print(f"Connecting to '{DB_FILE}'...")
        
        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='historical_data_cache'")
        if cursor.fetchone():
            print("Found 'historical_data_cache' table. Clearing its contents...")
            
            cursor.execute("SELECT COUNT(*) FROM historical_data_cache")
            count_before = cursor.fetchone()[0]

            if count_before == 0:
                print("Cache table is already empty. No action needed.")
            else:
                cursor.execute("DELETE FROM historical_data_cache")
                conn.commit()
                print(f"Successfully deleted {count_before} cached item(s). Your trade history is safe.")
        else:
            print("Table 'historical_data_cache' not found. Nothing to clear.")

    except sqlite3.Error as e:
        print(f"An error occurred: {e}")
    finally:
        if conn:
            conn.close()
            print("Database connection closed.")

if __name__ == "__main__":
    clear_historical_cache()

