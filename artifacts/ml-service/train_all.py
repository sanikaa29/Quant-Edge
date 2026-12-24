"""
Script to pre-train all ML models for the Watchlist universe.
Iterates over all defined stocks in models.data.STOCKS, fetches data, 
and runs the forecast pipeline to trigger on-the-fly training and saving of models.
"""

import sys
import os
import time

# Add the ml-service directory to the Python path
sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from models.data import get_ohlcv, list_symbols
from models.pipeline import forecast_symbol

def main():
    symbols = list_symbols()
    print(f"Found {len(symbols)} stocks. Beginning pre-training pipeline...")
    
    success_count = 0
    fail_count = 0
    
    for i, symbol in enumerate(symbols):
        print(f"[{i+1}/{len(symbols)}] Training models for {symbol}...")
        
        try:
            # Fetch history (Yahoo Finance, or simulated if unavailable)
            df = get_ohlcv(symbol, days=252)

            # Forecasting trains and saves the XGBoost and LSTM models
            forecast_symbol(symbol, use_cache=False)
            success_count += 1
            print(f"    -> Trained models for {symbol} ({df.attrs.get('source')} data).")
        except Exception as e:
            fail_count += 1
            print(f"    -> ERROR training {symbol}: {e}")
            

    print("\n--- Pre-training Complete ---")
    print(f"Successfully pre-trained: {success_count} stocks")
    print(f"Failed: {fail_count} stocks")

if __name__ == "__main__":
    main()
