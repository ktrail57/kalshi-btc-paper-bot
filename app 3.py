from datetime import datetime, timezone, timedelta
import requests
import streamlit as st

KALSHI = "https://external-api.kalshi.com/trade-api/v2"
COINBASE_SPOT = "https://api.coinbase.com/v2/prices/BTC-USD/spot"
COINBASE_CANDLES = "https://api.exchange.coinbase.com/products/BTC-USD/candles"
SERIES = "KXBTC15M"

st.set_page_config(page_title="BTC 15m Paper Bot", page_icon="₿", layout="centered")
st.title("₿ Kalshi BTC 15-minute bot")
st.caption("Live public data · Paper trading only · No real orders")


def get_json(url, params=None):
    response = requests.get(
        url, params=params, timeout=15,
        headers={"User-Agent": "BTC-Paper-Research/1.0", "Accept": "application/json"}
    )
    if response.status_code == 429:
        retry_after = response.headers.get("Retry-After", "30")
        raise requests.HTTPError(
            f"Kalshi rate limit reached (HTTP 429). Wait at least {retry_after} seconds, then tap Refresh.",
            response=response
        )
    response.raise_for_status()
    return response.json()


def money(value):
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def cents(value):
    try:
        return f"{float(value) * 100:.0f}¢"
    except (TypeError, ValueError):
        return "—"


def as_dollars(value):
    if value is None:
        return None
    number = float(value)
    return number / 100 if number > 1 else number


@st.cache_data(ttl=30)
def fetch_spot():
    data = get_json(COINBASE_SPOT)
    return float(data["data"]["amount"])


@st.cache_data(ttl=60)
def fetch_candles():
    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=20)
    rows = get_json(COINBASE_CANDLES, {
        "granularity": 60,
        "start": start.isoformat(),
        "end": end.isoformat(),
    })
    # Coinbase candle format: [time, low, high, open, close, volume]
    cleaned = sorted(rows, key=lambda row: row[0])
    return [{"time": datetime.fromtimestamp(row[0], timezone.utc),
             "low": float(row[1]), "high": float(row[2]),
             "open": float(row[3]), "close": float(row[4]),
             "volume": float(row[5])} for row in cleaned]


@st.cache_data(ttl=45)
def fetch_markets():
    data = get_json(f"{KALSHI}/markets", {
        "series_ticker": SERIES, "status": "open", "limit": 100
    })
    return data.get("markets", [])


@st.cache_data(ttl=30)
def fetch_book(ticker):
    return get_json(f"{KALSHI}/markets/{ticker}/orderbook")


def parse_levels(book, key):
    orderbook = book.get("orderbook_fp") or book.get("orderbook") or book
    levels = orderbook.get(key, [])
    parsed = []
    for level in levels:
        try:
            if isinstance(level, dict):
                price = level.get("price_dollars", level.get("price"))
                quantity = level.get("quantity", level.get("count", level.get("size", 0)))
            else:
                price, quantity = level[0], level[1]
            parsed.append((float(price), float(quantity)))
        except (TypeError, ValueError, IndexError):
            continue
    return sorted(parsed, key=lambda item: item[0], reverse=True)


def get_quote(book):
    yes_bids = parse_levels(book, "yes_dollars") or parse_levels(book, "yes")
    no_bids = parse_levels(book, "no_dollars") or parse_levels(book, "no")
    yes_bid = yes_bids[0][0] if yes_bids else None
    no_bid = no_bids[0][0] if no_bids else None
    yes_ask = 1 - no_bid if no_bid is not None else None
    no_ask = 1 - yes_bid if yes_bid is not None else None
    return yes_bid, yes_ask, no_bid, no_ask


def choose_market(markets):
    now = datetime.now(timezone.utc)
    upcoming = []
    for market in markets:
        close = market.get("close_time") or market.get("expiration_time")
        try:
            close_dt = datetime.fromisoformat(close.replace("Z", "+00:00"))
            if close_dt >= now:
                upcoming.append((close_dt, market))
        except (AttributeError, ValueError):
            continue
    return min(upcoming, key=lambda item: item[0])[1] if upcoming else None


def pct_change(old, new):
    if not old:
        return None
    return (new / old - 1) * 100


# Session-only paper ledger. It can reset if the hosted app restarts.
if "cash" not in st.session_state:
    st.session_state.cash = 50.0
if "trades" not in st.session_state:
    st.session_state.trades = []

st.sidebar.header("Paper account")
st.sidebar.metric("Available cash", money(st.session_state.cash))
st.sidebar.caption("Starting practice balance: $50.00")
st.sidebar.caption("Updates are manual to protect the public data feed.")
if st.sidebar.button("Refresh market data"):
    st.cache_data.clear()
    st.rerun()

try:
    spot = fetch_spot()
    candles = fetch_candles()
    markets = fetch_markets()
    market = choose_market(markets)

    st.metric("BTC spot · Coinbase", money(spot))
    st.caption("Coinbase is a reference price. It may differ from the index used to settle a Kalshi contract.")

    if len(candles) >= 16:
        closes = [candle["close"] for candle in candles]
        change_5m = pct_change(closes[-6], closes[-1])
        change_15m = pct_change(closes[-16], closes[-1])
        st.subheader("BTC momentum")
        m1, m2 = st.columns(2)
        m1.metric("Approx. 5-minute move", f"{change_5m:+.3f}%")
        m2.metric("Approx. 15-minute move", f"{change_15m:+.3f}%")
        chart_data = {"BTC close": [c["close"] for c in candles]}
        st.line_chart(chart_data, height=180)
    else:
        change_5m = change_15m = None
        st.warning("Not enough one-minute candles yet to calculate momentum.")

    if not market:
        st.warning("No currently open KXBTC15M contract was returned. Check again shortly.")
        yes_bid = yes_ask = no_bid = no_ask = None
        ticker = None
    else:
        ticker = market.get("ticker", "")
        st.subheader("Current Kalshi contract")
        st.write(market.get("title") or ticker)
        st.caption(f"Ticker: {ticker} · Closes: {market.get('close_time', '—')}")
        book = fetch_book(ticker)
        yes_bid, yes_ask, no_bid, no_ask = get_quote(book)
        q1, q2, q3, q4 = st.columns(4)
        q1.metric("YES bid", cents(yes_bid) if yes_bid is not None else "—")
        q2.metric("YES ask", cents(yes_ask) if yes_ask is not None else "—")
        q3.metric("NO bid", cents(no_bid) if no_bid is not None else "—")
        q4.metric("NO ask", cents(no_ask) if no_ask is not None else "—")

    st.divider()
    st.subheader("Bot signal")
    # Deliberately conservative descriptive signal: it does not claim a win probability.
    if change_5m is None or change_15m is None:
        st.warning("NO SIGNAL — waiting for enough price history.")
    elif change_5m >= 0.025 and change_15m >= 0.04:
        st.success("BULLISH MOMENTUM WATCH")
        st.write("BTC has moved upward over both measured windows. This is a direction-only observation, not a BUY YES recommendation.")
    elif change_5m <= -0.025 and change_15m <= -0.04:
        st.warning("BEARISH MOMENTUM WATCH")
        st.write("BTC has moved downward over both measured windows. This is a direction-only observation, not a BUY NO recommendation.")
    else:
        st.info("NO TRADE — momentum is mixed or too small.")
        st.write("The bot is waiting for a clearer move instead of forcing a trade.")

    st.caption("Signal thresholds are experimental rules, not a tested prediction model. Spot momentum alone does not establish contract value or an edge.")

    st.divider()
    st.subheader("Paper trade")
    if market and ticker:
        side = st.radio("Practice contract", ["YES", "NO"], horizontal=True)
        suggested_entry = yes_ask if side == "YES" else no_ask
        if suggested_entry is None or not (0 < suggested_entry < 1):
            st.warning("No valid offer is visible for this side. Do not guess an entry price.")
        else:
            entry = st.number_input(
                "Practice entry price (dollars per contract)",
                min_value=0.01, max_value=0.99,
                value=float(round(suggested_entry, 2)), step=0.01
            )
            quantity = st.number_input("Number of contracts", min_value=1, max_value=20, value=1, step=1)
            cost = entry * quantity
            st.write(f"Practice cost: **{money(cost)}** · Gross payout if correct: **{money(quantity)}**")
            if st.button("Record paper trade", disabled=cost > st.session_state.cash):
                st.session_state.cash = round(st.session_state.cash - cost, 2)
                st.session_state.trades.insert(0, {
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "ticker": ticker, "side": side, "price": entry,
                    "qty": int(quantity), "cost": cost, "status": "OPEN"
                })
                st.success("Practice trade recorded. Settle it after the actual market resolves.")

except requests.RequestException as error:
    st.error(f"A live data source could not be reached: {error}")
    st.caption("The public feed may be temporarily unavailable or rate-limited. No real trade was placed.")
except Exception as error:
    st.error(f"The market data could not be read: {error}")
    st.caption("No real trade was placed. The provider response may have changed.")

st.divider()
st.subheader("Paper trade history")
if not st.session_state.trades:
    st.caption("No practice trades recorded yet.")
else:
    for index, trade in enumerate(st.session_state.trades):
        with st.container(border=True):
            st.write(f"**{trade['side']} · {trade['qty']} contracts**")
            st.caption(f"{trade['ticker']} · {trade['time']} · Entry {trade['price']:.2f} · Cost {money(trade['cost'])} · {trade['status']}")
            if trade["status"] == "OPEN":
                win_col, loss_col = st.columns(2)
                if win_col.button("Settle as WIN", key=f"win_{index}"):
                    st.session_state.cash = round(st.session_state.cash + trade["qty"], 2)
                    trade["status"] = "WIN"
                    st.rerun()
                if loss_col.button("Settle as LOSS", key=f"loss_{index}"):
                    trade["status"] = "LOSS"
                    st.rerun()

st.caption("Paper fills are simplified: no fees, slippage, queue position, or partial fills. This experimental signal is not financial advice and has not been validated for profitability.")
st.caption("Data refresh is manual. Cached quotes reduce repeat requests; after a 429 error, wait before refreshing.")
