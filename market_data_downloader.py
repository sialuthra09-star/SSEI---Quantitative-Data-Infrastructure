r"""
SSEI simple data downloader - ONE file. Put it in the same folder as .env and access_token.txt.
Run:   python market_data_downloader.py
Needs: pip install kiteconnect pandas pyarrow requests python-dotenv

What it does:
 1. Logs in to Kite with .env (KITE_API_KEY) + access_token.txt  (never prints them)
 2. Downloads NSE daily bhavcopies 1-Jan-2026 .. 1-Nov-2026 (official traded value, series, ISIN)
 3. Top 1000 companies = NSE series EQ + equity-share ISIN, ranked by actual traded value
    (TtlTrfVal) over 1-May-2026 .. 31-Oct-2026
 4. Liquid ETFs (bond ETFs excluded, LIQUIDCASE always included) and market indices
 5. Downloads daily OHLCV from Kite for all of them (resumes if stopped; failures logged)
 6. Writes SSEI_OUTPUT\*.parquet and SSEI_OUTPUT\DOWNLOAD_ERRORS.csv
"""
import io
import time
import zipfile
from datetime import date, timedelta
from pathlib import Path
import os

import pandas as pd
import requests
from dotenv import load_dotenv
from kiteconnect import KiteConnect

# ----------------------------- settings -----------------------------
HERE = Path(__file__).resolve().parent
START, END = date(2026, 1, 1), date(2026, 11, 1)            # OHLCV download period
RANK_START, RANK_END = date(2026, 5, 1), date(2026, 10, 31)  # six-month ranking window
TOP_N = 1000
ETF_MIN_MEDIAN_VALUE = 1e7      # Rs 1 crore median daily traded value
ETF_MIN_DAYS_RATIO = 0.90       # traded on 90% of window days
ETF_ALWAYS = ["LIQUIDCASE"]
EQUITY_ISIN = r"^INE[A-Z0-9]{4}01[A-Z0-9]{2}[0-9]$"   # equity shares only (no NCDs, bonds, SGBs, ETFs)
BOND_WORDS = r"BOND|GILT|G-?SEC|SDL|T-?BILL|TREASURY|DEBT|IBX|CRISIL|TARGET MAT|MONEY MARKET"
INDEX_EXCLUDE = r"\bGS\b|G-?SEC|GILT|BOND|SDL|T-?BILL|1D RATE|\bRATE\b|DEBT|CRISIL|IBX"
NSE_BHAV = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{}_F_0000.csv.zip"

# Own folder names so they never clash with existing files called "data" or "output"
OUT = HERE / "SSEI_OUTPUT"
BHAV_DIR = HERE / "SSEI_CACHE" / "bhav"
KITE_DIR = HERE / "SSEI_CACHE" / "kite"
for p in (OUT, BHAV_DIR, KITE_DIR):
    if p.exists() and not p.is_dir():
        raise SystemExit(f"A file named {p.name} is in the way at {p}. Rename that file and run again.")
    p.mkdir(parents=True, exist_ok=True)
errors = []


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# ----------------------------- 1. Kite login -----------------------------
def kite_login():
    load_dotenv(HERE / ".env")
    api_key = os.getenv("KITE_API_KEY")
    token_file = HERE / "access_token.txt"
    if not api_key:
        raise SystemExit(f"KITE_API_KEY not found in {HERE / '.env'}")
    if not token_file.exists():
        raise SystemExit(f"access_token.txt not found in {HERE}")
    kite = KiteConnect(api_key=api_key)
    kite.set_access_token(token_file.read_text().strip())
    try:
        kite.profile()
    except Exception:
        raise SystemExit("Kite login failed - access token expired or wrong. Generate today's token.") from None
    log("Kite login OK")
    return kite


def kite_daily(kite, token, start, end, tries=5):
    for i in range(tries):
        try:
            time.sleep(0.35)  # Kite allows 3 requests/second
            return kite.historical_data(int(token), f"{start} 00:00:00", f"{end} 23:59:59", "day")
        except Exception as e:
            name = type(e).__name__
            if name in ("TokenException", "PermissionException"):
                raise SystemExit(f"Kite stopped the run: {name}. Regenerate token / check historical subscription.")
            if name == "InputException" or i == tries - 1:
                raise
            time.sleep(2 ** i)


# ----------------------------- 2. NSE bhavcopies -----------------------------
session = requests.Session()
session.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0 Safari/537.36",
                        "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"})


def get_bhav(d):
    cache = BHAV_DIR / f"{d:%Y%m%d}.parquet"
    if cache.exists():
        return pd.read_parquet(cache)
    url = NSE_BHAV.format(f"{d:%Y%m%d}")
    for i in range(4):
        try:
            time.sleep(0.6)
            r = session.get(url, timeout=60)
            if r.status_code == 200 and r.content[:2] == b"PK":
                with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                    df = pd.read_csv(z.open(z.namelist()[0]), dtype=str)
                df.columns = [c.strip() for c in df.columns]
                df = pd.DataFrame({
                    "date": d, "symbol": df["TckrSymb"].str.strip(), "series": df["SctySrs"].str.strip(),
                    "isin": df["ISIN"].str.strip(), "name": df["FinInstrmNm"].str.strip(),
                    "close": pd.to_numeric(df["ClsPric"], errors="coerce"),
                    "volume": pd.to_numeric(df["TtlTradgVol"], errors="coerce"),
                    "traded_value": pd.to_numeric(df["TtlTrfVal"], errors="coerce")})
                df.to_parquet(cache, index=False)
                return df
            if i == 0:
                session.get("https://www.nseindia.com", timeout=30)  # refresh NSE cookies
        except requests.RequestException:
            pass
        time.sleep(2 ** i)
    errors.append({"stage": "NSE_BHAVCOPY", "symbol": "", "date": d, "error": "download failed"})
    return None


# ----------------------------- main -----------------------------
def main():
    kite = kite_login()
    nse_ins = pd.DataFrame(kite.instruments("NSE"))
    bse_ins = pd.DataFrame(kite.instruments("BSE"))

    # Trading days = days NIFTY 50 traded (handles holidays automatically)
    nifty_tok = nse_ins.loc[(nse_ins.segment == "INDICES") & (nse_ins.tradingsymbol == "NIFTY 50"),
                            "instrument_token"].iloc[0]
    days = sorted(pd.to_datetime([c["date"] for c in kite_daily(kite, nifty_tok, START, END)]).date)
    rank_days = [d for d in days if RANK_START <= d <= RANK_END]
    log(f"{len(days)} trading days; ranking window has {len(rank_days)}; downloading NSE bhavcopies...")

    frames = []
    for n, d in enumerate(days, 1):
        b = get_bhav(d)
        if b is not None:
            frames.append(b)
        if n % 25 == 0:
            log(f"  bhavcopy {n}/{len(days)}")
    bhav = pd.concat(frames, ignore_index=True)
    missing = [e["date"] for e in errors if e["stage"] == "NSE_BHAVCOPY" and e["date"] in rank_days]
    if missing:
        pd.DataFrame(errors).to_csv(OUT / "DOWNLOAD_ERRORS.csv", index=False)
        raise SystemExit(f"{len(missing)} bhavcopy days missing in ranking window {missing[:5]} - run again "
                         "(downloaded days are cached and skipped).")
    win = bhav[bhav.date.isin(rank_days)]
    last = win[win.date == rank_days[-1]]

    # 3. Top 1000 companies: series EQ + equity ISIN on last day, ranked by actual traded value
    eligible = last[(last.series == "EQ") & last["isin"].str.match(EQUITY_ISIN, na=False)]
    w = win[(win.series == "EQ") & win["isin"].isin(eligible["isin"])]
    rank = (w.groupby("isin").agg(traded_value_6m=("traded_value", "sum"), trading_days=("date", "nunique"))
            .reset_index().sort_values("traded_value_6m", ascending=False).head(TOP_N))
    top = rank.merge(eligible[["isin", "symbol", "name"]], on="isin")
    top.insert(0, "rank", range(1, len(top) + 1))
    top.insert(1, "company_id", ["SSEI-C-" + i for i in top["isin"]])
    top["exchange"], top["security_type"] = "NSE", "EQUITY_SHARE"
    log(f"Top companies selected: {len(top)}")

    # 4a. Liquid ETFs: mutual-fund-unit ISIN (INF) in EQ series, bond ETFs excluded
    etf_last = last[(last.series == "EQ") & last["isin"].str.startswith("INF", na=False)]
    etf_last = etf_last[~etf_last["name"].str.upper().str.contains(BOND_WORDS, regex=True, na=False)
                        | etf_last.symbol.isin(ETF_ALWAYS)]
    ew = win[win["isin"].isin(etf_last["isin"])].pivot_table(index="date", columns="isin", values="traded_value",
                                                        aggfunc="sum").reindex(rank_days)
    stats = pd.DataFrame({"median_daily_value": ew.fillna(0).median(), "days_ratio": ew.notna().mean()})
    etfs = etf_last.merge(stats, left_on="isin", right_index=True)
    etfs = etfs[((etfs.median_daily_value >= ETF_MIN_MEDIAN_VALUE) & (etfs.days_ratio >= ETF_MIN_DAYS_RATIO))
                | etfs.symbol.isin(ETF_ALWAYS)].sort_values("median_daily_value", ascending=False)
    etfs = etfs[["symbol", "isin", "name", "median_daily_value", "days_ratio"]].copy()
    etfs.insert(0, "security_id", ["SSEI-E-" + i for i in etfs["isin"]])
    etfs["exchange"], etfs["security_type"] = "NSE", "ETF"
    log(f"Liquid ETFs selected: {len(etfs)}")

    # 4b. Market indices (debt/rate indices excluded)
    idx = pd.concat([nse_ins[nse_ins.segment == "INDICES"], bse_ins[bse_ins.segment == "INDICES"]])
    idx = idx[~idx.tradingsymbol.str.upper().str.contains(INDEX_EXCLUDE, regex=True)]
    indices = idx[["exchange", "tradingsymbol", "name", "instrument_token"]].drop_duplicates("instrument_token")
    indices.insert(0, "security_id", ["SSEI-I-" + str(t) for t in indices.instrument_token])
    indices["security_type"] = "INDEX"
    log(f"Indices selected: {len(indices)}")

    top.to_parquet(OUT / "TOP_1000_COMPANIES.parquet", index=False)
    etfs.to_parquet(OUT / "LIQUID_ETFS.parquet", index=False)
    indices.to_parquet(OUT / "MARKET_INDICES.parquet", index=False)

    # 5. Kite daily OHLCV (one file per instrument = resume point)
    eq = nse_ins[(nse_ins.segment == "NSE") & (nse_ins.instrument_type == "EQ")].set_index("tradingsymbol")
    jobs = [("COMPANY", r.company_id, r.symbol, r.isin, "NSE") for r in top.itertuples()]
    jobs += [("ETF", r.security_id, r.symbol, r.isin, "NSE") for r in etfs.itertuples()]
    jobs += [("INDEX", r.security_id, r.tradingsymbol, None, r.exchange) for r in indices.itertuples()]
    idx_tok = dict(zip(indices.security_id, indices.instrument_token))
    daily = []
    for n, (etype, eid, sym, isin, exch) in enumerate(jobs, 1):
        tok = idx_tok[eid] if etype == "INDEX" else (eq.loc[sym, "instrument_token"] if sym in eq.index else None)
        if tok is None:
            errors.append({"stage": "KITE_MAPPING", "symbol": sym, "date": "", "error": "not in Kite instruments"})
            continue
        f = KITE_DIR / f"{exch}_{int(tok)}.parquet"
        if not f.exists():
            try:
                c = pd.DataFrame(kite_daily(kite, tok, START, END))
                if c.empty:
                    errors.append({"stage": "KITE_HISTORICAL", "symbol": sym, "date": "", "error": "no candles"})
                    continue
                c["date"] = pd.to_datetime(c["date"]).dt.date
                c[["date", "open", "high", "low", "close", "volume"]].to_parquet(f, index=False)
            except Exception as e:
                errors.append({"stage": "KITE_HISTORICAL", "symbol": sym, "date": "", "error": f"{type(e).__name__}"})
                continue  # not saved -> retried next run
        c = pd.read_parquet(f)
        c["entity_type"], c["entity_id"], c["symbol"], c["isin"], c["exchange"] = etype, eid, sym, isin, exch
        daily.append(c)
        if n % 50 == 0:
            log(f"  Kite {n}/{len(jobs)}")

    # 6. Combine, add actual traded value from NSE, validate, save
    d = pd.concat(daily, ignore_index=True)
    tv = bhav[["date", "isin", "traded_value"]].dropna(subset=["isin"]).drop_duplicates(["date", "isin"])
    d = d.merge(tv.rename(columns={"traded_value": "trading_value"}), on=["date", "isin"], how="left")
    d.loc[d.entity_type == "INDEX", ["volume", "trading_value"]] = None
    bad = ((d[["open", "high", "low", "close"]] <= 0).any(axis=1) | (d.high < d[["open", "close", "low"]].max(axis=1))
           | (d.low > d[["open", "close", "high"]].min(axis=1)))
    if bad.any():
        d[bad].to_csv(OUT / "INVALID_ROWS.csv", index=False)
    d = d[~bad].drop_duplicates(["entity_id", "date"]).sort_values(["entity_type", "entity_id", "date"])
    d = d[["date", "entity_type", "entity_id", "symbol", "exchange", "isin", "open", "high", "low", "close",
           "volume", "trading_value"]]
    d.to_parquet(OUT / "DAILY_OHLCV.parquet", index=False)
    pd.DataFrame(errors, columns=["stage", "symbol", "date", "error"]).to_csv(OUT / "DOWNLOAD_ERRORS.csv", index=False)
    log(f"DONE: {len(d):,} daily rows, {d.entity_id.nunique()} securities, {len(errors)} errors, "
        f"{int(bad.sum())} invalid rows removed. Files are in {OUT}")


if __name__ == "__main__":
    main()
