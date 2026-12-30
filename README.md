# SSEI Quantitative Data Infrastructure

Python scripts that collect daily Indian market data (NSE stocks, ETFs and indices), save it in tidy files, and upload it to cloud storage (Backblaze B2).

This is an early, rough version that I made for my own understanding of how market data can be extracted, saved and uploaded to cloud storage. It is not the final production pipeline

## What the scripts do, in order

```
1. zerodha - token extraction.py     log in to Zerodha once a day and save today's access token
          |
2. market_data_downloader.py         pick the stocks, ETFs and indices, download their daily prices
          |
3. sep 2026  nse bhavcopy.py         (separate helper) combine one month of NSE daily files into one Excel sheet
          |
4. Pushing data to blackblaze.py     upload the finished data file to Backblaze B2
```

## The files

### 1. `zerodha - token extraction.py`: daily login to Zerodha

Zerodha's Kite API needs a fresh access token every day. This script:

- reads your Kite API key and secret from the `.env` file;
- opens the Zerodha login page in your browser;
- after you log in, catches Zerodha's reply on your own computer (at `http://127.0.0.1:8000/callback`);
- turns it into today's access token and saves it in `access_token.txt`, next to the script.

Run it once each morning before downloading data. The token stops working at the end of the day.

### 2. `market_data_downloader.py`: choose the securities and download daily prices

The main script. It:

1. **Logs in to Kite** using the API key in `.env` and the token in `access_token.txt`. It never prints either of them.
2. **Downloads NSE's daily bhavcopy files** (NSE's official end-of-day file) for 1 Jan 2026 to 1 Nov 2026. They give each stock's series, ISIN and actual traded value.
3. **Picks the top 1,000 companies**: shares in NSE's EQ series with an equity-share ISIN, ranked by total traded value over 1 May 2026 to 31 Oct 2026.
4. **Picks the liquid ETFs**: ETFs with a median daily traded value of at least Rs 1 crore that traded on at least 90% of the days. Bond ETFs are left out, and LIQUIDCASE is always included. It also picks the **market indices** on NSE and BSE (debt and interest-rate indices are left out).
5. **Downloads the daily open, high, low, close and volume** from Kite for all of them. Each security is saved as soon as it downloads, so if the run stops, running it again picks up where it left off.
6. **Combines everything, checks it and saves it.** It adds the traded value from NSE's files, removes impossible rows (a price of zero or less, or a high below the low) and saves the results.

**Output files** (in the `SSEI_OUTPUT` folder):

| File | What it holds |
|---|---|
| `TOP_1000_COMPANIES.parquet` | the 1,000 companies with rank, ID, symbol, ISIN and six-month traded value |
| `LIQUID_ETFS.parquet` | the ETFs chosen, with their median daily traded value |
| `MARKET_INDICES.parquet` | the NSE and BSE indices chosen |
| `DAILY_OHLCV.parquet` | one row per security per day: open, high, low, close, volume and traded value |
| `DOWNLOAD_ERRORS.csv` | anything that failed to download, and why |
| `INVALID_ROWS.csv` | rows removed for impossible prices (only created if there are any) |

Downloaded files are also kept in `SSEI_CACHE`, so a second run doesn't download them again.

**IDs used:** companies are `SSEI-C-<ISIN>`, ETFs are `SSEI-E-<ISIN>` and indices are `SSEI-I-<Kite instrument token>`.

**To change the dates** or the number of companies, edit the settings at the top of the file (`START`, `END`, `RANK_START`, `RANK_END`, `TOP_N`).

### 3. `sep 2026  nse bhavcopy.py`: combine a month of NSE daily files into Excel

Takes NSE equity bhavcopy CSV files that are already saved in a folder, keeps only the days in the chosen month (September 2026 by default), and writes them into one Excel workbook with a `DATA_DATE` column.

Before running it, set these at the top of the file:

- `START_DATE` and `END_DATE`: the month to combine;
- `RAW_DIR`: the folder holding the daily CSV files (named `NSE_Equity_Bhavcopy_YYYYMMDD.csv`);
- `OUTPUT_FILE`: where to save the Excel file.

The script that downloads those daily CSV files isn't in this repository yet.

### 4. `Pushing data to blackblaze.py`: upload to Backblaze B2

Uploads the combined data file `ALL_NSE_STOCKS_2025_2026.parquet` to the `SSEIQuantTradingStorage` bucket, in the `Sia/` folder, then checks the uploaded file's size. The Backblaze keys are read from the `.env` file.

The script that builds `ALL_NSE_STOCKS_2025_2026.parquet` isn't in this repository yet. Put that file in the same folder as the script before running it.

## Setup

**1. Install Python packages**

```
pip install -r requirements.txt
```

**2. Create a `.env` file** in the same folder as the scripts:

```
KITE_API_KEY=your_kite_api_key
KITE_API_SECRET=your_kite_api_secret
B2_KEY_ID=your_backblaze_key_id
B2_APPLICATION_KEY=your_backblaze_application_key
```

You also need a Kite Connect subscription with historical data, and the redirect URL in your Kite app settings must be `http://127.0.0.1:8000/callback`.

**3. Run, in this order**

```
python "zerodha - token extraction.py"
python market_data_downloader.py
python "Pushing data to blackblaze.py"
```

## Keeping keys safe

- Keys and tokens live only in `.env` and `access_token.txt`. **Never commit these two files.** The `.gitignore` file in this repository keeps them, and the downloaded data folders, out of Git.
- None of the scripts print the API secret, the access token or the Backblaze keys.
- If a key is ever shared by mistake, create a new one in Zerodha or Backblaze straight away and delete the old one.

## Known limits

- The date ranges are fixed in the scripts (2026). Change the settings at the top of each file for other periods.
- The downloader uses Kite's prices, which are adjusted by Zerodha for corporate actions such as splits and bonuses. They aren't adjusted using an exchange-backed method.
- Prices come from NSE only; BSE is used only for index prices.
- The scripts that create the monthly CSV files and the combined `ALL_NSE_STOCKS_2025_2026.parquet` file aren't included yet.
