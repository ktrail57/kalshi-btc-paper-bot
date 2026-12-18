import csv
import io
import math
import re
from decimal import Decimal, InvalidOperation
import statistics
from datetime import datetime, timedelta, timezone
import requests
import streamlit as st

KALSHI = 'https://external-api.kalshi.com/trade-api/v2'
COINBASE = 'https://api.exchange.coinbase.com'
ASSETS = ['BTC','ETH','SOL','XRP','DOGE','BNB','HYPE','NEAR','ZEC']
st.set_page_config(page_title='Multi-Crypto 15m Research Bot', layout='wide')
st.title('Kalshi multi-crypto 15-minute research bot')
st.warning('Paper research only. No orders are placed. Kalshi perpetual reference snapshots are experimental, not the official 60-second settlement average or a validated win probability.')

def get_json(url, params=None):
    r = requests.get(url, params=params, timeout=12, headers={'User-Agent':'CryptoResearch/2.0'})
    r.raise_for_status()
    return r.json()


# Public read-only endpoint. The perpetual reference is in USD per API
# contract; normalize using the two scaling fields documented by Kalshi.
# This is a point-in-time reference snapshot, not the raw settlement feed.
INDEX_NAMES = {
    'BTC': ('BRTI', 'bitcoin'), 'ETH': ('ETHUSD_RTI', 'ethereum'),
    'SOL': ('SOLUSD_RTI', 'solana'), 'XRP': ('XRPUSD_RTI', 'xrp'),
    'DOGE': ('DOGEUSD_RTI', 'dogecoin'), 'BNB': ('BNBUSD_RTI', 'bnb'),
    'HYPE': ('HYPEUSD_RTI', 'hyperliquid'), 'NEAR': ('NEARUSD_RTI', 'near'),
    'ZEC': ('ZECUSD_RTI', 'zcash'),
}
MAX_REFERENCE_AGE = 30
OBSERVATION_MIN_SECONDS = 120
OBSERVATION_MAX_SECONDS = 180

def positive_decimal(value):
    try:
        d = Decimal(str(value))
        return d if d.is_finite() and d > 0 else None
    except (InvalidOperation, ValueError, TypeError):
        return None

def parse_reference(payload, symbol, now=None):
    if not isinstance(payload, dict):
        return None, 'Unexpected response format'
    m = payload.get('market')
    if not isinstance(m, dict) or m.get('ticker') != f'KX{symbol}PERP':
        return None, 'Perpetual ticker could not be verified'
    r = m.get('reference_price')
    if not isinstance(r, dict):
        return None, 'Reference price not present'
    p = positive_decimal(r.get('price'))
    size = positive_decimal(m.get('contract_size'))
    multiplier = positive_decimal(m.get('underlying_multiplier'))
    if p is None or size is None or multiplier is None:
        return None, 'Reference or contract unit metadata missing'
    try:
        ts = int(r['ts_ms'])
        timestamp = datetime.fromtimestamp(ts / 1000, timezone.utc)
        age = ((now or datetime.now(timezone.utc)) - timestamp).total_seconds()
        if age < -2 or age > MAX_REFERENCE_AGE:
            return None, 'Reference timestamp is stale or invalid'
        scale = size * multiplier
        price = p / scale
        # The last reported decimal digit in the per-contract quote is
        # normalized as well; treat differences within half a unit as ties.
        resolution = Decimal(1).scaleb(p.as_tuple().exponent) / scale
        if not price.is_finite() or price <= 0:
            return None, 'Invalid normalized reference price'
        return dict(price=price, resolution=resolution, timestamp=timestamp,
                    age=max(0.0, age), ticker=m['ticker']), ''
    except (ArithmeticError, KeyError, TypeError, ValueError, OverflowError):
        return None, 'Reference timestamp or scaling could not be verified'

@st.cache_data(ttl=5, show_spinner=False)
def perpetual_market(symbol):
    return get_json(f'{KALSHI}/margin/markets/KX{symbol}PERP')

def get_reference(symbol):
    try:
        return parse_reference(perpetual_market(symbol), symbol)
    except requests.RequestException as e:
        status = e.response.status_code if e.response is not None else None
        return None, f'Reference lookup unavailable (HTTP {status})' if status else 'Reference network request failed'
    except (ValueError, TypeError):
        return None, 'Reference response could not be read'

def verified_threshold(m, symbol):
    if not str(m.get('ticker', '')).startswith(f'KX{symbol}15M-'):
        return None, '15-minute contract ticker not verified'
    strike = positive_decimal(m.get('floor_strike'))
    if strike is None or m.get('strike_type') not in ('greater', 'greater_or_equal'):
        return None, 'Opening threshold or strike rule missing/unsupported'
    if m.get('is_provisional') is True:
        return None, 'Contract is provisional'
    rules = ' '.join(str(m.get(k) or '') for k in ('rules_primary', 'rules_secondary')).lower()
    feed, asset_name = INDEX_NAMES[symbol]
    normalized = re.sub(r'[^a-z0-9]', '', rules)
    index_named = re.sub(r'[^a-z0-9]', '', feed.lower()) in normalized
    asset_named = re.search(r'\b' + re.escape(asset_name) + r'\b', rules) is not None
    cf_named = ('cfbenchmarks' in normalized or
                re.search(r'\bcf\s+' + re.escape(asset_name) + r'\b', rules) is not None)
    if not (index_named or (asset_named and cf_named)):
        return None, 'Matching CF index not identified in contract rules'
    return strike, ''

def snapshot_baseline(ref, strike, strike_type):
    if ref is None or strike is None:
        return None, 'Reference or verified opening threshold unavailable'
    if strike_type not in ('greater', 'greater_or_equal'):
        return None, 'Unsupported strike rule'
    delta = ref['price'] - strike
    if abs(delta) <= ref['resolution'] / 2:
        return None, 'Difference within reference quote rounding'
    return ('YES' if delta > 0 else 'NO'), ''

def csv_export(records):
    buffer = io.StringIO()
    fields = ['asset', 'ticker', 'observed_at', 'close_time', 'seconds_left',
              'reference_price', 'reference_time', 'threshold', 'direction',
              'reason', 'outcome', 'grading']
    writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    writer.writerows(records)
    return buffer.getvalue()

@st.cache_data(ttl=20, show_spinner=False)
def candles(symbol):
    end = datetime.now(timezone.utc).replace(second=0,microsecond=0)
    data = get_json(f'{COINBASE}/products/{symbol}-USD/candles', {'granularity':60,'start':(end-timedelta(minutes=299)).isoformat(),'end':end.isoformat()})
    return sorted([r for r in data if r[0]+60 <= end.timestamp()])

@st.cache_data(ttl=10, show_spinner=False)
def market(symbol):
    rows = get_json(f'{KALSHI}/markets', {'series_ticker':f'KX{symbol}15M','status':'open','limit':100}).get('markets',[])
    now = datetime.now(timezone.utc)
    valid = []
    for m in rows:
        try:
            t = datetime.fromisoformat(m['close_time'].replace('Z','+00:00'))
            if t > now: valid.append((t,m))
        except (KeyError,ValueError,TypeError): pass
    return min(valid,key=lambda x:x[0])[1] if valid else None

@st.cache_data(ttl=5, show_spinner=False)
def quotes(ticker):
    b = get_json(f'{KALSHI}/markets/{ticker}/orderbook')
    book = b.get('orderbook_fp') or b.get('orderbook') or b
    def bid(side):
        key = side+'_dollars' if side+'_dollars' in book else side
        values=[]
        for level in book.get(key,[]) or []:
            try:
                p=float(level[0]) / (1 if key.endswith('_dollars') else 100)
                if 0 < p < 1: values.append(p)
            except (ValueError,TypeError,IndexError): pass
        return max(values,default=None)
    y,n=bid('yes'),bid('no')
    return y, round(1-n,4) if n is not None else None,n,round(1-y,4) if y is not None else None

def signal(rows):
    if len(rows)<31: return None
    rows=rows[-31:]
    if any(b[0]-a[0]!=60 for a,b in zip(rows,rows[1:])): return None
    c=[float(r[4]) for r in rows]; v=[float(r[5]) for r in rows]
    if min(c)<=0: return None
    m=[100*(c[-1]/c[-1-k]-1) for k in (1,5,15)]
    def rsi_at(prices):
        d=[b-a for a,b in zip(prices[-15:],prices[-14:])]
        gain=sum(max(x,0) for x in d); loss=sum(max(-x,0) for x in d)
        return 100*gain/(gain+loss) if gain+loss else 50
    rsi=rsi_at(c); slope=rsi-rsi_at(c[:-3])
    vol=statistics.pstdev([100*(b/a-1) for a,b in zip(c,c[1:])])
    baseline=statistics.mean(v[:-3]); ratio=statistics.mean(v[-3:])/baseline if baseline>0 else None
    clamp=lambda x:max(-1,min(1,x))
    scale=max(vol,.01)
    score=sum(w*clamp(x) for w,x in zip([.15,.30,.25,.20,.10],[m[0]/(2*scale),m[1]/(2*scale*math.sqrt(5)),m[2]/(2*scale*math.sqrt(15)),(rsi-50)/25,slope/15]))
    score*=min(1,max(0,ratio)) if ratio is not None else 0
    aligned=all(x>0 for x in m) if score>0 else all(x<0 for x in m)
    direction=('Bullish' if score>0 else 'Bearish') if abs(score)>=.55 and aligned else 'Neutral'
    return dict(price=c[-1],direction=direction,score=score,m=m,rsi=rsi,slope=slope,vol=vol,volume=ratio)

@st.cache_data(ttl=300,show_spinner=False)
def history(symbol):
    end=datetime.now(timezone.utc).replace(second=0,microsecond=0)
    data={}
    for i in range(8):
        stop=end-timedelta(minutes=299*i)
        start=stop-timedelta(minutes=299)
        batch=get_json(f'{COINBASE}/products/{symbol}-USD/candles',{'granularity':60,'start':start.isoformat(),'end':stop.isoformat()})
        for r in batch:
            if start.timestamp()<=r[0]<stop.timestamp(): data[r[0]]=r
    return sorted(data.values())

def backtest(rows):
    wins=losses=skipped=0
    for i in range(30,len(rows)-15,15):
        if any(b[0]-a[0]!=60 for a,b in zip(rows[i:i+16],rows[i+1:i+16])): continue
        s=signal(rows[i-30:i+1])
        if not s or s['direction']=='Neutral': skipped+=1; continue
        delta=rows[i+15][4]-rows[i][4]
        if not delta: skipped+=1; continue
        if (delta>0)==(s['direction']=='Bullish'): wins+=1
        else: losses+=1
    return wins,losses,skipped

@st.cache_data(ttl=20,show_spinner=False)
def result(ticker):
    m = get_json(f'{KALSHI}/markets/{ticker}').get('market',{})
    outcome = m.get('result')
    return outcome if m.get('status') in ('finalized','settled') and outcome in ('yes','no') else None

def cents(p): return '—' if p is None else f'{p*100:.1f}¢'

if 'cash' not in st.session_state: st.session_state.cash=50.0
if 'trades' not in st.session_state: st.session_state.trades=[]
if 'observations' not in st.session_state: st.session_state.observations={}
st.sidebar.metric('Paper cash',f'${st.session_state.cash:.2f}')
selected=st.sidebar.multiselect('Cryptocurrencies',ASSETS,default=['BTC','ETH','SOL'])
refresh=st.sidebar.selectbox('Refresh seconds',[10,15,30,60],index=1)
show_backtest=st.sidebar.checkbox('Show Coinbase historical direction research',value=False)

@st.fragment(run_every=refresh)
def dashboard():
    for symbol in selected:
        with st.container(border=True):
            st.subheader(symbol)
            try:
                s=None; rows=candles(symbol); s=signal(rows)
                if s:
                    st.metric('Coinbase spot (last completed minute)',f"${s['price']:,.4f}")
                    st.metric('Coinbase technical direction',s['direction'] if s['direction']!='Neutral' else 'Neutral')
                    st.metric('Signal strength (not probability)',f"{abs(s['score'])*100:.0f}/100")
                    st.caption('Momentum 1m / 5m / 15m: '+' / '.join(f'{x:+.3f}%' for x in s['m']))
                    st.caption(f"RSI {s['rsi']:.1f} | RSI change (3m) {s['slope']:+.1f} | Minute-return volatility {s['vol']:.4f}%")
                    if s['volume'] is not None: st.caption(f"Volume vs average: {s['volume']:.2f}x")
                else: st.info('Insufficient continuous candle data.')
                if show_backtest:
                    w,l,skipped=backtest(history(symbol))
                    st.metric('Historical direction accuracy',f'{100*w/(w+l):.1f}%' if w+l else 'Not enough data')
                    st.caption(f'Correct: {w} | Incorrect: {l}. Skipped: {skipped}. Up to 40 hours of Coinbase history; not Kalshi contract accuracy. Experimental fixed thresholds, not validated.')
            except Exception as e: st.warning(f'Price feed unavailable: {e}')
            try:
                m=market(symbol)
                if not m:
                    st.info('No open contract returned.'); continue
                ticker=m['ticker']; st.write(m.get('title',ticker)); st.caption(f"{ticker} | Closes {m.get('close_time','—')}")
                close_time=datetime.fromisoformat(m['close_time'].replace('Z','+00:00'))
                strike, strike_reason=verified_threshold(m,symbol)
                ref, ref_reason=get_reference(symbol)
                now=datetime.now(timezone.utc)
                remaining=(close_time-now).total_seconds()
                if remaining <= 0:
                    st.info('Contract closed while data was loading.')
                    continue
                st.metric('Time remaining',f'{int(remaining)//60}m {int(remaining)%60}s')
                if ref is not None:
                    st.metric('Kalshi perpetual reference (USD/coin)',f"${ref['price']:,.6f}")
                    st.caption(f"{ref['ticker']} | {INDEX_NAMES[symbol][0]} | Source age {ref['age']:.1f}s | Normalized snapshot, not official settlement average")
                else:
                    st.warning(f'Kalshi reference unavailable: {ref_reason}. Coinbase is shown for context only.')
                if strike is not None:
                    st.metric('Official opening threshold (market metadata)',f'${strike:,.6f}')
                else:
                    st.warning(strike_reason)
                if ref is not None and strike is not None:
                    st.metric('Reference minus opening threshold',f"{ref['price']-strike:+,.6f} USD")
                side_estimate, baseline_reason=snapshot_baseline(ref,strike,m.get('strike_type'))
                reason=ref_reason or strike_reason or baseline_reason
                st.metric('Experimental snapshot baseline',side_estimate or 'NO SIGNAL')
                if reason: st.caption(reason)
                st.caption('Compares the current reference snapshot with the opening threshold; actual outcomes use the official closing-minute average.')
                if m.get('rules_primary'):
                    with st.expander('Contract rules'):
                        st.write(m['rules_primary'])
                        if m.get('rules_secondary'): st.write(m['rules_secondary'])
                observations=st.session_state.observations
                if ticker not in observations and OBSERVATION_MIN_SECONDS <= remaining <= OBSERVATION_MAX_SECONDS:
                    observations[ticker]=dict(asset=symbol,ticker=ticker,observed_at=now.isoformat(),
                        close_time=close_time.isoformat(),seconds_left=round(remaining,1),
                        reference_price=str(ref['price']) if ref else '',
                        reference_time=ref['timestamp'].isoformat() if ref else '',
                        threshold=str(strike) if strike is not None else '',
                        direction=side_estimate or 'NO SIGNAL',reason=reason,
                        outcome='',grading='Pending')
                if ticker in observations:
                    st.caption(f"Research observation recorded: {observations[ticker]['direction']} ({observations[ticker]['seconds_left']:.0f}s left).")
                else:
                    st.caption('One automatic paper research observation per contract, when 2–3 minutes remain and this page is open.')
                yb,ya,nb,na=quotes(ticker)
                cols=st.columns(2)
                cols[0].metric('YES ask',cents(ya)); cols[1].metric('NO ask',cents(na))
                st.caption(f'YES bid {cents(yb)} | NO bid {cents(nb)}')
                side=st.radio('Paper side',['YES','NO'],horizontal=True,key=f'side_{ticker}')
                price=ya if side=='YES' else na
                if price is None or not .01<=price<=.99:
                    st.info('No offer within the supported 1–99 cent range.'); continue
                entry=st.number_input('Paper entry price ($)',min_value=.01,max_value=.99,value=max(.01,min(.99,round(price,2))),step=.01,key=f'entry_{ticker}_{side}')
                qty=st.number_input('Contracts',1,20,1,key=f'qty_{ticker}_{side}')
                cost=round(entry*qty,2)
                st.write(f'Cost ${cost:.2f} | Gross profit if correct ${qty-cost:.2f} before fees')
                if st.button('Record paper position',key=f'record_{ticker}_{side}',disabled=cost>st.session_state.cash):
                    st.session_state.cash=round(st.session_state.cash-cost,2)
                    st.session_state.trades.insert(0,dict(ticker=ticker,side=side,qty=qty,cost=cost,status='OPEN'))
                    st.rerun()
            except Exception as e: st.warning(f'Contract feed unavailable: {e}')
    st.subheader('Kalshi settlement research')
    records=list(st.session_state.observations.values())
    for row in records:
        if row['grading'] != 'Pending': continue
        if datetime.now(timezone.utc) < datetime.fromisoformat(row['close_time']): continue
        try:
            outcome=result(row['ticker'])
            if outcome in ('yes','no'):
                row['outcome']=outcome.upper()
                row['grading']='Skipped' if row['direction']=='NO SIGNAL' else ('Correct' if row['direction']==row['outcome'] else 'Incorrect')
        except Exception:
            pass
    correct=sum(r['grading']=='Correct' for r in records)
    incorrect=sum(r['grading']=='Incorrect' for r in records)
    skipped=sum(r['grading']=='Skipped' for r in records)
    pending=sum(r['grading']=='Pending' for r in records)
    scored=correct+incorrect
    c1,c2,c3=st.columns(3)
    c1.metric('Settled baseline accuracy',f'{100*correct/scored:.1f}%' if scored else 'Not enough data')
    c2.metric('Graded observations',scored)
    c3.metric('Skipped / pending',f'{skipped} / {pending}')
    st.caption(f'Correct {correct} | Incorrect {incorrect} | {len(records)} total observations. Only logged open-page observations are included. This is not calibrated or a trading edge.')
    if records:
        by_asset=[]
        for asset in sorted({r['asset'] for r in records}):
            group=[r for r in records if r['asset']==asset]
            wins=sum(r['grading']=='Correct' for r in group)
            losses=sum(r['grading']=='Incorrect' for r in group)
            by_asset.append(dict(asset=asset,correct=wins,incorrect=losses,
                skipped=sum(r['grading']=='Skipped' for r in group),
                pending=sum(r['grading']=='Pending' for r in group),
                accuracy=f'{100*wins/(wins+losses):.1f}%' if wins+losses else '—'))
        st.dataframe(by_asset,use_container_width=True)
    if records:
        st.dataframe(list(reversed(records)),use_container_width=True)
        st.download_button('Export research log (CSV)',data=csv_export(records),file_name='kalshi_settlement_research.csv',mime='text/csv',key='export_observations')
    else:
        st.info('Keep the page open through a 2–3 minute remaining window to collect the first observation.')
    st.caption('The research log is session-only; export it before closing or reloading this page.')
    st.subheader('Paper trade log')
    for i,t in enumerate(st.session_state.trades):
        st.write(f"{t['ticker']} | {t['side']} | {t['qty']} | {t['status']}")
        if t['status']=='OPEN':
            try:
                outcome=result(t['ticker'])
                if outcome in ('yes','no'):
                    t['status']='WIN' if outcome.upper()==t['side'] else 'LOSS'
                    if t['status']=='WIN': st.session_state.cash+=t['qty']
                    st.rerun()
            except Exception:
                st.caption('Settlement lookup unavailable; position remains open.')
    st.caption('Paper records are session-only. No fees or slippage modeled. Settlement checked against reported YES/NO results; other outcomes remain open.')
    st.caption('Updated '+datetime.now(timezone.utc).strftime('%H:%M:%S UTC'))

dashboard()
