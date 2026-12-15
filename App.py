import math
import statistics
import time
from datetime import datetime, timedelta, timezone

import requests
import streamlit as st

# Public market-data endpoints only. This app never places orders.
KALSHI = "https://external-api.kalshi.com/trade-api/v2"
COINBASE_EXCHANGE = "https://api.exchange.coinbase.com"

ASSETS = {
    "BTC": {"name": "Bitcoin", "series": "KXBTC15M", "product": "BTC-USD"},
    "ETH": {"name": "Ethereum", "series": "KXETH15M", "product": "ETH-USD"},
    "SOL": {"name": "Solana", "series": "KXSOL15M", "product": "SOL-USD"},
    "XRP": {"name": "XRP", "series": "KXXRP15M", "product": "XRP-USD"},
    "DOGE": {"name": "Dogecoin", "series": "KXDOGE15M", "product": "DOGE-USD"},
    "BNB": {"name": "BNB", "series": "KXBNB15M", "product": "BNB-USD"},
    "HYPE": {"name": "Hyperliquid", "series": "KXHYPE15M", "product": "HYPE-USD"},
    "NEAR": {"name": "NEAR", "series": "KXNEAR15M", "product": "NEAR-USD"},
    "ZEC": {"name": "Zcash", "series": "KXZEC15M", "product": "ZEC-USD"},
}

st.set_page_config(page_title="Multi-Crypto 15m Research Bot", page_icon="📈", layout="wide")
st.title("📈 Kalshi multi-crypto 15-minute research bot")
st.caption("Read-only market data · Paper positions only · No order placement")
st.warning(
    "Research prototype, not a calibrated forecasting model. Coinbase candles are a "
    "single-exchange proxy; many Kalshi crypto contracts settle from a CF Benchmarks "
    "index and a 60-second averaging rule. Always check each contract's rules."
)


def get_json(url, params=None):
    response = requests.get(
        url,
        params=params,
        timeout=12,
        headers={"User-Agent": "Kalshi-Multi-Crypto-Research/1.0"},
    )
    response.raise_for_status()
    return response.json()


def as_dollars(value):
    if value is None:
        return None
    number = float(value)
    return number / 100 if number > 1 else number


def money(value):
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return "—"


def cents(value):
    try:
        return f"{float(value) * 100:.1f}¢"
    except (TypeError, ValueError):
        return "—"


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None


@st.cache_data(ttl=12, show_spinner=False)
def fetch_markets(series):
    data = get_json(
        f"{KALSHI}/markets",
        {"series_ticker": series, "status": "open", "limit": 100},
    )
    return data.get("markets", [])


@st.cache_data(ttl=5, show_spinner=False)
def fetch_orderbook(ticker):
    return get_json(f"{KALSHI}/markets/{ticker}/orderbook")


@st.cache_data(ttl=12, show_spinner=False)
def fetch_candles(product):
    # Coinbase Exchange public endpoint: 1-minute OHLCV candles.
    end = datetime.now(timezone.utc)
    start = end - timedelta(minutes=300)
    data = get_json(
        f"{COINBASE_EXCHANGE}/products/{product}/candles",
        {
            "granularity": 60,
            "start": start.isoformat(),
            "end": end.isoformat(),
        },
    )
    # Coinbase returns [time, low, high, open, close, volume], newest first.
    candles = []
    for row in data:
        try:
            candles.append(
                {
                    "time": int(row[0]),
                    "low": float(row[1]),
                    "high": float(row[2]),
                    "open": float(row[3]),
                    "close": float(row[4]),
                    "volume": float(row[5]),
                }
            )
        except (TypeError, ValueError, IndexError):
            continue
    return sorted(candles, key=lambda item: item["time"])


def choose_market(markets):
    now = datetime.now(timezone.utc)
    candidates = []
    for market in markets:
        close_time = parse_time(market.get("close_time") or market.get("expiration_time"))
        if close_time and close_time >= now:
            candidates.append((close_time, market))
    return min(candidates, key=lambda item: item[0])[1] if candidates else None


def orderbook_levels(book, side):
    orderbook = book.get("orderbook_fp") or book.get("orderbook") or book
    keys = [f"{side}_dollars", side]
    levels = []
    for key in keys:
        raw_levels = orderbook.get(key, [])
        if raw_levels:
            for level in raw_levels:
                try:
                    if isinstance(level, dict):
                        price = level.get("price_dollars", level.get("price"))
                        quantity = level.get("quantity", level.get("count", level.get("size")))
                    else:
                        price, quantity = level[0], level[1]
                    levels.append((as_dollars(price), float(quantity)))
                except (TypeError, ValueError, IndexError):
                    continue
            break
    return sorted(
        [(price, qty) for price, qty in levels if price is not None],
        key=lambda item: item[0],
        reverse=True,
    )


def get_quotes(book):
    yes_levels = orderbook_levels(book, "yes")
    no_levels = orderbook_levels(book, "no")
    yes_bid = yes_levels[0][0] if yes_levels else None
    no_bid = no_levels[0][0] if no_levels else None
    yes_ask = 1 - no_bid if no_bid is not None else None
    no_ask = 1 - yes_bid if yes_bid is not None else None
    return yes_bid, yes_ask, no_bid, no_ask, yes_levels, no_levels


def pct_change(current, prior):
    if prior is None or prior == 0:
        return None
    return (current / prior - 1) * 100


def clamp(value, low=-1.0, high=1.0):
    return max(low, min(high, value))


def calculate_signal(candles):
    closes = [c["close"] for c in candles]
    volumes = [c["volume"] for c in candles]
    if len(closes) < 16:
        return None

    current = closes[-1]
    m1 = pct_change(current, closes[-2])
    m5 = pct_change(current, closes[-6])
    m15 = pct_change(current, closes[-16])

    # RSI(14), using simple average gains/losses as a transparent approximation.
    changes = [closes[i] - closes[i - 1] for i in range(len(closes) - 14, len(closes))]
    gains = [change for change in changes if change > 0]
    losses = [-change for change in changes if change < 0]
    avg_gain = sum(gains) / 14
    avg_loss = sum(losses) / 14
    if avg_loss == 0:
        rsi = 100.0 if avg_gain > 0 else 50.0
    else:
        rs = avg_gain / avg_loss
        rsi = 100 - (100 / (1 + rs))

    prior_volumes = volumes[-16:-1]
    average_volume = sum(prior_volumes) / len(prior_volumes) if prior_volumes else 0
    volume_ratio = volumes[-1] / average_volume if average_volume > 0 else None

    # Normalize each momentum horizon so a single large move cannot dominate.
    components = [
        clamp((m1 or 0) / 0.12),
        clamp((m5 or 0) / 0.30),
        clamp((m15 or 0) / 0.60),
        clamp((rsi - 50) / 25),
    ]
    weights = [0.20, 0.35, 0.30, 0.15]
    score = sum(component * weight for component, weight in zip(components, weights))

    if score >= 0.18:
        direction = "Bullish"
    elif score <= -0.18:
        direction = "Bearish"
    else:
        direction = "Neutral"

    # This is signal strength, NOT a win probability.
    strength = round(50 + abs(score) * 50)
    return {
        "price": current,
        "m1": m1,
        "m5": m5,
        "m15": m15,
        "rsi": rsi,
        "volume_ratio": volume_ratio,
        "score": score,
        "direction": direction,
        "strength": strength,
    }


def backtest_signals(candles):
    completed = [
        c for c in candles
        if c["time"] + 60 <= time.time()
    ]

    wins = 0
    losses = 0

    for i in range(15, len(completed) - 15, 15):
        signal = calculate_signal(completed[:i + 1])

        if not signal or signal["direction"] == "Neutral":
            continue

        start = completed[i]["close"]
        end = completed[i + 15]["close"]

        if end == start:
            continue

        correct = (
            (signal["direction"] == "Bullish" and end > start)
            or
            (signal["direction"] == "Bearish" and end < start)
        )

        if correct:
            wins += 1
        else:
            losses += 1

    total = wins + losses

    return {
        "wins": wins,
        "losses": losses,
        "accuracy": wins / total * 100 if total else None
    }

def fmt_pct(value):
    return f"{value:+.3f}%" if value is not None else "—"


# Paper account
if "cash" not in st.session_state:
    st.session_state.cash = 50.0
if "trades" not in st.session_state:
    st.session_state.trades = []

st.sidebar.header("Paper account")
st.sidebar.metric("Available cash", money(st.session_state.cash))
st.sidebar.caption("Starting balance: $50.00 · Simulated only")
selected_assets = st.sidebar.multiselect(
    "Cryptocurrencies to scan",
    options=list(ASSETS.keys()),
    default=["BTC", "ETH", "SOL"],
    format_func=lambda symbol: f"{symbol} — {ASSETS[symbol]['name']}",
)
refresh = st.sidebar.selectbox("Refresh interval", [10, 15, 30, 60], index=1)
st.sidebar.caption("A refresh does not guarantee a new candle or quote.")

if not selected_assets:
    st.info("Choose at least one cryptocurrency in the sidebar.")
else:
    signal_rows = []
    market_rows = []
    errors = []

    with st.spinner("Loading market data and 1-minute candles..."):
        for symbol in selected_assets:
            asset = ASSETS[symbol]
            try:
                candles = fetch_candles(asset["product"])
                signal = calculate_signal(candles)
                markets = fetch_markets(asset["series"])
                market = choose_market(markets)
                signal_rows.append((symbol, signal, candles))
                market_rows.append((symbol, market))
            except requests.RequestException as exc:
                errors.append(f"{symbol}: data request failed ({exc})")
                signal_rows.append((symbol, None, []))
                market_rows.append((symbol, None))
            except Exception as exc:
                errors.append(f"{symbol}: {exc}")
                signal_rows.append((symbol, None, []))
                market_rows.append((symbol, None))

    st.subheader("Live directional scan")
    
    for symbol, signal, candles in signal_rows:
        results = backtest_signals(candles)
        accuracy = results["accuracy"]
        if accuracy is not None:
            st.write(f"{symbol} accuracy: {accuracy:.1f}%")
            st.caption(f"Correct: {results['wins']} | Incorrect: {results['losses']}")
        else:
            st.caption(f"{symbol}: Not enough test data")

    columns = st.columns(min(3, len(selected_assets)))
    for index, (symbol, signal, candles) in enumerate(signal_rows):
        with columns[index % len(columns)]:
            st.container(border=True)
            st.markdown(f"**{symbol} · {ASSETS[symbol]['name']}**")
            if signal:
                st.metric("Reference price", money(signal["price"]))
                st.metric("Direction", signal["direction"], f"Signal strength: {signal['strength']}/100")
                st.caption(
                    f"1m {fmt_pct(signal['m1'])} · 5m {fmt_pct(signal['m5'])} · "
                    f"15m {fmt_pct(signal['m15'])}"
                )
                st.caption(
                    f"RSI: {signal['rsi']:.1f} · "
                    f"Last-minute volume vs avg: "
                    f"{signal['volume_ratio']:.2f}x" if signal["volume_ratio"] is not None
                    else f"RSI: {signal['rsi']:.1f} · Volume ratio unavailable"
                )
            else:
                st.warning("Not enough usable candle data or feed unavailable.")

    st.divider()
    st.subheader("Current Kalshi contracts")

    for symbol, market in market_rows:
        with st.container(border=True):
            st.markdown(f"**{symbol} — {ASSETS[symbol]['name']}**")
            if not market:
                st.warning(
                    f"No open market was returned for {ASSETS[symbol]['series']}. "
                    "The series may be unavailable, temporarily empty, or named differently."
                )
                continue

            ticker = market.get("ticker", "")
            close_time = market.get("close_time") or market.get("expiration_time")
            st.write(market.get("title") or ticker)
            st.caption(f"Ticker: {ticker} · Closes: {close_time or '—'}")

            try:
                book = fetch_orderbook(ticker)
                yes_bid, yes_ask, no_bid, no_ask, yes_levels, no_levels = get_quotes(book)
                q1, q2, q3, q4 = st.columns(4)
                q1.metric("YES bid", cents(yes_bid))
                q2.metric("YES ask", cents(yes_ask))
                q3.metric("NO bid", cents(no_bid))
                q4.metric("NO ask", cents(no_ask))

                signal = next((row[1] for row in signal_rows if row[0] == symbol), None)
                if signal:
                    st.write(
                        f"**Technical direction:** {signal['direction']} "
                        f"(signal strength {signal['strength']}/100; not a probability)."
                    )
                st.caption(
                    "Do not translate a bullish/bearish technical signal directly into YES/NO. "
                    "Read the exact contract wording and settlement rules first."
                )

                side = st.radio(
                    f"Paper position side — {symbol}",
                    ["YES", "NO"],
                    horizontal=True,
                    key=f"side_{symbol}_{ticker}",
                )
                suggested_price = yes_ask if side == "YES" else no_ask
                if suggested_price is None or not (0 < suggested_price < 1):
                    st.warning("No usable offer is available in the current order book.")
                else:
                    entry = st.number_input(
                        "Estimated entry price ($ per contract)",
                        min_value=0.01,
                        max_value=0.99,
                        value=float(round(suggested_price, 2)),
                        step=0.01,
                        key=f"entry_{symbol}_{ticker}_{side}",
                    )
                    quantity = st.number_input(
                        "Contracts",
                        min_value=1,
                        max_value=20,
                        value=1,
                        step=1,
                        key=f"qty_{symbol}_{ticker}_{side}",
                    )
                    cost = entry * quantity
                    st.write(
                        f"Estimated cost: **{money(cost)}** · "
                        f"Gross payout if correct: **{money(quantity)}** · "
                        f"Gross profit before fees: **{money(quantity - cost)}**"
                    )
                    if st.button(
                        f"Record {symbol} paper position",
                        key=f"record_{symbol}_{ticker}_{side}",
                        disabled=cost > st.session_state.cash,
                    ):
                        st.session_state.cash = round(st.session_state.cash - cost, 2)
                        st.session_state.trades.insert(
                            0,
                            {
                                "time": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z"),
                                "symbol": symbol,
                                "ticker": ticker,
                                "side": side,
                                "price": entry,
                                "qty": int(quantity),
                                "cost": cost,
                                "status": "OPEN",
                            },
                        )
                        st.success("Paper position recorded. No real order was placed.")
            except requests.RequestException as exc:
                st.error(f"Could not load this order book: {exc}")

    if errors:
        with st.expander("Data-feed warnings"):
            for error in errors:
                st.write(f"- {error}")

st.divider()
st.subheader("Paper trade log")
if not st.session_state.trades:
    st.caption("No paper positions recorded yet.")
else:
    for index, trade in enumerate(st.session_state.trades):
        with st.container(border=True):
            st.write(
                f"**{trade['symbol']} · {trade['side']} · {trade['qty']} contracts** "
                f"— {trade['ticker']}"
            )
            st.caption(
                f"{trade['time']} · Entry {trade['price']:.2f} · "
                f"Cost {money(trade['cost'])} · {trade['status']}"
            )
            if trade["status"] == "OPEN":
                left, right = st.columns(2)
                if left.button("Settle as WIN", key=f"win_{index}"):
                    st.session_state.cash = round(
                        st.session_state.cash + trade["qty"], 2
                    )
                    trade["status"] = "WIN"
                    st.rerun()
                if right.button("Settle as LOSS", key=f"loss_{index}"):
                    trade["status"] = "LOSS"
                    st.rerun()

st.caption(
    "Model notes: momentum and RSI are transparent heuristic features, not trained "
    "probabilities. No fees, slippage, queue position, partial fills, or settlement-index "
    "basis are modeled. A WIN returns $1 per contract; a LOSS returns $0. Verify the "
    "settlement terms and manually settle paper positions after resolution."
)
st.caption(f"Last refresh: {datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}")
time.sleep(0.1)
st.markdown(f'<meta http-equiv="refresh" content="{refresh}">', unsafe_allow_html=True)
