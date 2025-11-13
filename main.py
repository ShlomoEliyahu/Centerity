import requests
import json
import os
import sqlite3
from datetime import datetime
import argparse
import time
from typing import Optional, Dict, Any, List


FRANKFURTER_ENDPOINT = "https://api.frankfurter.dev/v1/latest"

TTL_MINUTES = 20

DB = "foreign_exchange.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS rates (
  currency TEXT PRIMARY KEY,
  rate REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS metadata (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


def get_latest_data(retries: int = 3, delay: float = 1.0, timeout: float = 3.0) -> Dict[str, Any]:
    last_error = None

    for attempt in range(1, retries + 1):
        try:
            res = requests.get(FRANKFURTER_ENDPOINT, timeout=timeout)
            res.raise_for_status()
            return res.json()

        except Exception as e:
            last_error = e
            print(f"[WARN] API request failed (attempt {attempt}/{retries}): {e}")

            if attempt < retries:
                time.sleep(delay)

    raise Exception(f"API request failed after {retries} attempts: {last_error}")


def conn()-> sqlite3.Connection:
    os.makedirs(os.path.dirname(os.path.abspath(DB)), exist_ok=True)
    return sqlite3.connect(DB)

def ensure_db() -> None:
    with conn() as c:
        c.executescript(SCHEMA)
        c.execute(
            "INSERT OR IGNORE INTO metadata(key, value) VALUES (?, ?)",
            ('last_updated_time', None)
        )

def store_snapshot(api_json: Dict[str, Any]) -> None:
    rates = api_json.get("rates")
    if not isinstance(rates, dict):
        raise ValueError(f"expected dict under 'rates', got {type(rates).__name__}")

    now = str(datetime.now().strftime("%Y-%m-%d %H:%M"))
    rows = [(k.upper().strip(), float(v)) for k, v in rates.items()]

    with conn() as c:
        c.execute("BEGIN")
        c.execute("DELETE FROM rates")
        c.execute("INSERT INTO rates(currency, rate) VALUES(?,?)", ("EUR",1.0))
        c.executemany("INSERT INTO rates(currency, rate) VALUES(?,?)", rows)
        c.execute("REPLACE INTO metadata(key, value) VALUES('last_updated_time',?)", (now,))
        c.commit()


def should_update() -> bool:
    with conn() as c:
        row = c.execute("SELECT value FROM metadata WHERE key = 'last_updated_time'").fetchone()

    if not row or row[0] is None:
        return True

    last_time_str = row[0]
    last_time = datetime.strptime(last_time_str, "%Y-%m-%d %H:%M")
    now = datetime.now()
    diff_minutes = (now - last_time).total_seconds() / 60

    return diff_minutes >= TTL_MINUTES


def get_last_update_time() -> Optional[str]:
    with conn() as c:
        row = c.execute("SELECT value FROM metadata WHERE key='last_updated_time'").fetchone()
        return row[0] if row else None


def get_rate(currency: str) -> Optional[float]:
    code = currency.upper().strip()
    with conn() as c:
        row = c.execute("SELECT rate FROM rates WHERE currency=?", (code,)).fetchone()
        return float(row[0]) if row else None


def list_currencies() -> List[str]:
    with conn() as c:
        rows = c.execute("SELECT currency FROM rates ORDER BY currency").fetchall()
        return [r[0] for r in rows]

# main code
if __name__ == '__main__':

    parser = argparse.ArgumentParser(description="FX DB CLI")
    parser.add_argument("-c", "--currency", help="Currency pair in format FROM/TO (e.g. 'EUR/USD')")
    parser.add_argument("-a", "--amount", type=float, help="Amount to convert (only with -c)", default=None)
    parser.add_argument("-t", "--time", action="store_true", help="Show the last time the data was updated")
    parser.add_argument("-l", "--list", action="store_true", help="List all available currencies")
    args = parser.parse_args()

    ensure_db()


    return_json = {}


    if should_update():
        try:
            data = get_latest_data()
            store_snapshot(data)
        except Exception as e:
            return_json = {"warning": f"Something went wrong: {str(e)}"}

    if args.time:
        return_json["last_updated_time"] = get_last_update_time()

    if args.list:
        return_json["currencies"] = list_currencies()

    if args.amount is not None and not args.currency:
        print(json.dumps({
            "error": "The -a flag (amount) can only be used together with -c (currency pair)."
        }, ensure_ascii=False))
        raise SystemExit(1)

    elif args.currency:
        pair = args.currency.upper().strip()
        if "/" not in pair:
            print(json.dumps({"error": "Invalid format. Use 'FROM/TO' like 'EUR/USD'"},
                             ensure_ascii=False))
            raise SystemExit(1)
        from_cur, to_cur = [p.strip() for p in pair.split("/", 1)]

        amount = args.amount if args.amount is not None else 1.0

        r_from = get_rate(from_cur)
        r_to = get_rate(to_cur)
        if r_from is None:
            print(json.dumps(
                {"error": f"Currency not found: {from_cur}"},ensure_ascii=False
            ))
            raise SystemExit(1)
        if r_to is None:
            print(json.dumps(
                {"error": f"Currency not found: {to_cur}"},ensure_ascii=False
            ))
            raise SystemExit(1)

        rate_pair = round(r_to / r_from, 7)
        converted = round(amount * rate_pair, 3)

        return_json["conversion"] = {
            "from": from_cur,
            "to": to_cur,
            "amount": amount,
            "converted": converted,
            "rate": rate_pair
        }

    if not return_json:
        return_json = {"message": "No flags provided. Use -h for help."}

    print(json.dumps(return_json, ensure_ascii=False))

