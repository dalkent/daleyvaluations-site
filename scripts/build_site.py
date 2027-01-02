#!/usr/bin/env python3
"""build_site.py - Daley Valuations site builder.

v3 (2026-11-09): every method statement on the site is derived from the model.
Component labels key on the method label, numbers are read from valuation.py and
signals.py, and the methodology page must carry the same version as the vault
Valuation Methodology doc or the build stops.
"""
import argparse, json, sys, time, os, shutil, re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from jinja2 import Environment, FileSystemLoader, select_autoescape

REPO_ROOT = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_ROOT / "templates"

# Canonical JSON sources. The local data folder is the working copy maintained
# by run_daily.py / eToro.bat / website.bat --revalue. The same files are shared
# between the PC and the Mac through Google Drive "eToro Sync" by the eToro
# repo's scripts/run_guard.py.
#
# Defaults are platform-aware (2026-12-12), mirroring eToro/scripts/paths.py:
#   - an env var always wins (ETORO_DATA_DIR, ETORO_MASTER_JSON, ETORO_PORTFOLIO_JSON)
#   - Windows: C:/Users/Neil/ClaudeCode/eToro/data (unchanged)
#   - elsewhere (Mac): the eToro folder beside this repo, ~/ClaudeCode/eToro/data
if sys.platform == "win32":
    _DEFAULT_ETORO_DATA = "C:/Users/Neil/ClaudeCode/eToro/data"
else:
    _DEFAULT_ETORO_DATA = str(REPO_ROOT.parent / "eToro" / "data")
ETORO_DATA_DIR = Path(os.environ.get("ETORO_DATA_DIR", _DEFAULT_ETORO_DATA))
DEFAULT_DATA_FILE = Path(
    os.environ.get("ETORO_MASTER_JSON", str(ETORO_DATA_DIR / "etoro_master.json"))
)
DEFAULT_PORTFOLIO_FILE = Path(
    os.environ.get("ETORO_PORTFOLIO_JSON", str(ETORO_DATA_DIR / "combined_portfolio.json"))
)


def _cloudstorage_my_drive():
    """The Mac's Google Drive mount, ~/Library/CloudStorage/GoogleDrive-<account>/My Drive.
    Found by glob so no account address is written into this public repo."""
    found = sorted((Path.home() / "Library" / "CloudStorage").glob("GoogleDrive-*/My Drive"))
    return found[0] if found else Path.home() / "Library" / "CloudStorage" / "GoogleDrive" / "My Drive"


def _drive_dir():
    """Google Drive "My Drive" folder, as in eToro/scripts/paths.py.
    DRIVE_DIR wins; Windows is ~/My Drive; on the Mac the first that exists of
    the CloudStorage mount, ~/Google Drive/My Drive, ~/Google Drive."""
    if os.environ.get("DRIVE_DIR"):
        return Path(os.environ["DRIVE_DIR"])
    home = Path.home()
    if sys.platform == "win32":
        return home / "My Drive"
    candidates = [
        _cloudstorage_my_drive(),
        home / "Google Drive" / "My Drive",
        home / "Google Drive",
    ]
    for c in candidates:
        if c.exists():
            return c
    return candidates[0]


PRICE_CACHE_FILE = REPO_ROOT / ".price_cache.json"
PRICE_CACHE_TTL_HOURS = 1
DIVIDEND_CACHE_FILE = REPO_ROOT / ".dividend_cache.json"
DIVIDEND_CACHE_TTL_DAYS = 7

env = Environment(
    loader=FileSystemLoader(str(TEMPLATES_DIR)),
    autoescape=select_autoescape(["html"]),
    trim_blocks=True,
    lstrip_blocks=True,
)


def to_float(v):
    if v is None or v == "": return None
    try: return float(v)
    except (TypeError, ValueError): return None


def get_records(data, path):
    obj = data
    for key in path:
        obj = obj.get(key, {}) if isinstance(obj, dict) else {}
    return obj if isinstance(obj, list) else []


# The signal rule lives in ONE place: eToro/scripts/signals.py (2026-10-27).
# This repo sits beside the eToro folder (~/ClaudeCode/ on both machines); set
# ETORO_SCRIPTS_DIR to point elsewhere (e.g. on the Mac). No fallback copy on
# purpose: a silent local copy is exactly how the site drifted from the model.
ETORO_SCRIPTS_DIR = Path(os.environ.get("ETORO_SCRIPTS_DIR", REPO_ROOT.parent / "eToro" / "scripts"))


def _load_signals(path):
    """Load signals.py by exact file path, without touching sys.path (adding the
    eToro scripts dir to sys.path made importlib.reload(build_site) in the
    tracker pick up the eToro-side shim instead of this file)."""
    import importlib.util
    if "signals" in sys.modules:
        return sys.modules["signals"]
    p = Path(path) / "signals.py"
    if not p.exists():
        sys.exit(f"ERROR: signals.py not found in {path}. Set ETORO_SCRIPTS_DIR.")
    spec = importlib.util.spec_from_file_location("signals", p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["signals"] = mod
    spec.loader.exec_module(mod)
    return mod


_signals = _load_signals(ETORO_SCRIPTS_DIR)


# ── Model constants, read from the model's own source (2026-11-09) ─────────
# The site never types a model number by hand. Everything the methodology page
# and the ticker pages quote comes from valuation.py / signals.py at build time.
def _load_model_constants(scripts_dir):
    import ast
    src_path = Path(scripts_dir) / "valuation.py"
    if not src_path.exists():
        sys.exit(f"ERROR: valuation.py not found in {scripts_dir}. Set ETORO_SCRIPTS_DIR.")
    src = src_path.read_text(encoding="utf-8")
    out = {}
    for node in ast.parse(src).body:
        if (isinstance(node, ast.Assign) and len(node.targets) == 1
                and isinstance(node.targets[0], ast.Name) and node.targets[0].id.isupper()):
            try:
                out[node.targets[0].id] = ast.literal_eval(node.value)
            except Exception:
                pass
    # Values written inline in valuation.py rather than as named constants.
    # Each is checked against the source so a code change stops the build.
    inline = {
        "BETA_FLOOR_DEFAULT":   (0.5,  r'SECTOR_BETA_FLOOR\.get\(sector or "", 0\.5\)'),
        "BETA_CAP":             (2.5,  r"min\(beta or 1\.0, 2\.5\)"),
        "BETA_MISSING":         (1.0,  r"min\(beta or 1\.0, 2\.5\)"),
        "CEV_DISCOUNT":         (0.05, r"discount_pct: float = 0\.05"),
        "PE_ALT_BOOK_MULTIPLE": (1.10, r"val = book \* 1\.10"),
        "WINSOR_FACTOR":        (3,    r"upper, lower = med \* 3, med / 3"),
        "YIELD_DCF_CAP":        (2,    r"if dcf_v > 2 \* anchor_max"),
        "PB_CLAMP_LOW":         (0.3,  r"max\(0\.3, min\(3\.0, 1 \+ \(roe - ke\) / \(ke - g\)\)\)"),
        "PB_CLAMP_HIGH":        (3.0,  r"max\(0\.3, min\(3\.0, 1 \+ \(roe - ke\) / \(ke - g\)\)\)"),
        "DIV_CROSSCHECK":       (1.25, r"min\(_from_yield, _from_trail\) > 1\.25"),
    }
    for name, (val, pattern) in inline.items():
        if not re.search(pattern, src):
            sys.exit(f"ERROR: build_site.py expects {name}={val} in valuation.py "
                     f"(pattern {pattern!r} not found). Update the site to match the model.")
        out[name] = val
    for name in ("STRONG_BUY", "BUY", "FAIR", "SELL", "EPS_GUARD_LOW", "EPS_GUARD_HIGH",
                 "EPS_GUARD_BAND", "INVESTIGATE_BANDS"):
        out[name] = getattr(_signals, name)
    required = ("GROWTH_5Y", "TERMINAL_GROWTH", "PE_MULTIPLE", "RF_UK", "RF_US", "ERP",
                "SECTOR_BETA_FLOOR", "FCF_CONVERSION", "SKIP_DDM_SECTORS",
                "SKIP_FALLBACK_DCF_SECTORS", "NONFIN_ARCHETYPE_WEIGHTS",
                "SECTOR_DEFAULT_ARCHETYPE", "FIN_BLEND_WEIGHTS", "BANK_EM_PREMIUM",
                "CM_EV_EBITDA")
    missing = [k for k in required if k not in out]
    if missing:
        sys.exit(f"ERROR: constants missing from valuation.py: {missing}")
    return out


MODEL = _load_model_constants(ETORO_SCRIPTS_DIR)


# ── Methodology version check (2026-11-09) ─────────────────────────────────
# The methodology page states the vault doc version it matches. If the vault
# doc has moved on, the build stops, so the site cannot fall behind the model.
def _methodology_doc_path():
    if os.environ.get("METHODOLOGY_DOC"):
        return Path(os.environ["METHODOLOGY_DOC"])
    rel = Path("Daley's Brain") / "Projects" / "eToro & Investing" / "Reference" / \
        "Valuation Methodology" / "Valuation Methodology.md"
    home = Path.home()
    for drive in (home / "My Drive",
                  _cloudstorage_my_drive(),
                  home / "Google Drive" / "My Drive"):
        if (drive / rel).exists():
            return drive / rel
    return home / "My Drive" / rel


def methodology_doc_version():
    p = _methodology_doc_path()
    if not p.exists():
        sys.exit(f"ERROR: methodology doc not found at {p}. Set METHODOLOGY_DOC.")
    m = re.search(r"^version:\s*([0-9.]+)\s*$", p.read_text(encoding="utf-8"), re.MULTILINE)
    if not m:
        sys.exit(f"ERROR: no 'version:' line in {p}")
    return m.group(1)


def check_methodology_version(source_text):
    """Return the version stamped on the page; stop the build on a mismatch."""
    m = re.search(r'data-methodology-version="([0-9.]+)"', source_text)
    page_v = m.group(1) if m else None
    doc_v = methodology_doc_version()
    if page_v != doc_v:
        sys.exit(f"ERROR: methodology page is stamped v{page_v} but the vault doc is v{doc_v}. "
                 f"Update methodology_source.html to match the doc, then change its stamp.")
    return doc_v

SUBSTACK_URL = "https://daleyvaluations.substack.com"

_CLASS = {"Strong Buy": "sb", "Buy": "b", "Fair Value": "fv", "Sell": "s", "Strong Sell": "ss", "N/A": "na",
          "Under offer": "uo"}


def is_single_source(method):
    return _signals.is_single_source(method)


def signal_for(vr, method=None, ticker=None):
    """(label, css_class) for the published signal. Rule lives in signals.py;
    ticker enables the under-offer flag (2026-11-16)."""
    label = _signals.signal(vr, method, ticker)
    return label, _CLASS[label]


def source_marker(method):
    """(tag, tooltip) for thin valuations, or (None, None). Shown beside the signal."""
    m = str(method or "")
    if m.startswith("Analyst Consensus"):
        return "Consensus", "Target is the analyst consensus, not my model. Treat the signal with caution."
    if _signals.is_single_source(m):
        return "1 model", "Target rests on a single valuation method, so it has not been cross-checked. Treat the signal with caution."
    return None, None


def slug_for(ticker):
    return ticker.lower().replace(".", "-").replace("/", "-")


def fmt_price(v, currency=""):
    if v is None: return "—"
    if currency in ("GBp", "GBX"): return f"{v:,.1f}p"
    if currency == "USD": return f"${v:,.2f}"
    if currency == "GBP": return f"£{v:,.2f}"
    return f"{v:,.2f}"


def fmt_target(v, currency=""):
    if v is None: return "—"
    if currency in ("GBp", "GBX"): return f"{v * 100:,.1f}p"
    if currency == "USD": return f"${v:,.2f}"
    if currency == "GBP": return f"£{v:,.2f}"
    return f"{v:,.2f}"


def fmt_target_smart(v, currency, live_price):
    if v is None: return "—"
    if currency not in ("GBp", "GBX"): return fmt_target(v, currency)
    if live_price and live_price > 0:
        as_decimal = v * 100
        as_pence = v
        if 0.2 <= as_decimal / live_price <= 5.0:
            return f"{as_decimal:,.1f}p"
        if 0.2 <= as_pence / live_price <= 5.0:
            return f"{as_pence:,.1f}p"
    return f"{v * 100:,.1f}p"


def fmt_vr(v):
    if v is None: return "—"
    return f"{v:.2f}"


def _short_name(company):
    """Company name without a trailing plc / PLC / Plc, for page titles."""
    return re.sub(r"\s+(public limited company|plc)\.?$", "", (company or "").strip(), flags=re.I)


# Everyday names where trimming the legal name is not enough (2026-12-30).
SEARCH_NAMES = {
    "ADM.L": "Admiral", "BAB.L": "Babcock International", "BKG.L": "Berkeley Group", "BLND.L": "British Land",
    "BME.L": "B&M", "BRBY.L": "Burberry", "BT.A.L": "BT", "CCEP.L": "Coca-Cola Europacific Partners",
    "DNLM.L": "Dunelm", "FCIT.L": "F&C Investment Trust", "GAW.L": "Games Workshop", "GFRD.L": "Galliford Try",
    "HFD.L": "Halfords", "HSBA.L": "HSBC", "HWDN.L": "Howdens Joinery", "IAG.L": "IAG",
    "IHG.L": "InterContinental Hotels", "IHP.L": "IntegraFin", "JDW.L": "Wetherspoon", "LAND.L": "Land Securities",
    "LGEN.L": "Legal & General", "LLOY.L": "Lloyds", "LSEG.L": "London Stock Exchange Group",
    "MKS.L": "Marks & Spencer", "MTLN.L": "Metlen", "N91.L": "Ninety One", "NWG.L": "NatWest",
    "PAG.L": "Paragon Bank", "PCT.L": "Polar Capital Technology Trust", "PETS.L": "Pets at Home",
    "RIO.L": "Rio Tinto", "RKT.L": "Reckitt", "RR.L": "Rolls-Royce", "SAFE.L": "Safestore", "SBRY.L": "Sainsbury's",
    "SMT.L": "Scottish Mortgage", "UU.L": "United Utilities", "VOD.L": "Vodafone", "WEIR.L": "Weir Group",
}


def search_name(r):
    """The name people type into Google: no "The", no plc / AG / Ord."""
    if r["ticker"] in SEARCH_NAMES:
        return SEARCH_NAMES[r["ticker"]]
    name = re.sub(r"^The\s+", "", (r.get("company") or r["ticker"]).strip())
    return re.sub(r",?\s+(public limited company|p\.?l\.?c\.?|limited|ltd\.?|ag|s\.a\.|ord)$", "", name, flags=re.I)


def _title_target(r, currency):
    """Target for titles: whole pence at 100p and above, else one decimal."""
    t = fmt_target_smart(r.get("blended_target"), currency, r.get("live_price"))
    m = re.fullmatch(r"([\d,]+)\.(\d)p", t)
    if m and int(m.group(1).replace(",", "")) >= 100:
        return f"{m.group(1)}p"
    return t


def ticker_page_title(r, signal_label, currency):
    """Search-result title. Leads with the words people search for."""
    head = f"{search_name(r)} share price and valuation"
    if signal_label == "Under offer":
        return f"{head}: under offer"
    target = _title_target(r, currency)
    if target == "—" or signal_label in (None, "", "N/A", "—"):
        return head
    return f"{head}: target {target}, {signal_label}"


def ticker_page_description(r, signal_label, currency):
    """Search-result snippet: price, target, value ratio, signal, yield."""
    name = f"{search_name(r)} ({r['ticker']})"
    tail = "Updated weekly by Neil Daley, PhD."
    dy = r.get("dividend_yield")
    dy_text = f" Dividend yield {dy:.1%}." if dy else ""
    if signal_label == "Under offer":
        return f"{name} is under a takeover offer, so the model signal is suspended.{dy_text} {tail}"
    target = _title_target(r, currency)
    vr = fmt_vr(r.get("value_ratio"))
    if target == "—" or vr == "—" or signal_label in (None, "", "N/A", "—"):
        return f"{name} share price and valuation.{dy_text} {tail}"
    return (f"{name} share price {fmt_price(r.get('live_price'), currency)} against a target of {target}: "
            f"value ratio {vr}, {signal_label}.{dy_text} {tail}")


_VERDICT = {"Strong Buy": "undervalued", "Buy": "undervalued", "Fair Value": "close to fair value",
            "Sell": "overvalued", "Strong Sell": "overvalued"}


def plain_verdict(r, signal_label, currency):
    """One sentence saying what the model thinks. A model output, never advice."""
    name = search_name(r)
    if signal_label == "Under offer":
        return f"{name} is under a takeover offer, so the model signal is suspended."
    vr = r.get("value_ratio")
    if not vr or signal_label not in _VERDICT:
        return ""
    source = ("Based on the analyst consensus target, not my model"
              if str(r.get("model_method") or "").startswith("Analyst Consensus") else "On my valuation model")
    gap = round((vr - 1) * 100)
    where = "in line with" if gap == 0 else f"{abs(gap)}% {'above' if gap > 0 else 'below'}"
    return (f"{source}, {name} shares look {_VERDICT[signal_label]}: the target of "
            f"{fmt_target_smart(r.get('blended_target'), currency, r.get('live_price'))} is {where} "
            f"the price of {fmt_price(r.get('live_price'), currency)}.")


# Similar companies, linked from each ticker page (2026-12-30). Yahoo sectors are
# too broad for this (Consumer Cyclical holds hotels and housebuilders), so the
# groups are kept by hand. A ticker in no group falls back to its sector.
PEER_GROUPS = [
    ["LLOY.L", "BARC.L", "NWG.L", "HSBA.L", "STAN.L"],
    ["OSB.L", "PAG.L", "LLOY.L", "NWG.L"],
    ["PLUS.L", "TCAP.L", "AJB.L", "LSEG.L"],
    ["AV.L", "LGEN.L", "PRU.L", "SDLF.L", "MNG.L"],
    ["ADM.L", "HSX.L", "LRE.L", "BEZ.L", "AV.L"],
    ["ICG.L", "MNG.L", "N91.L", "JUP.L", "SDR.L"],
    ["STJ.L", "AJB.L", "IHP.L"],
    ["ALW.L", "FCIT.L", "SMT.L", "PCT.L"],
    ["BP.L", "SHEL.L", "HBR.L", "ENOG.L"],
    ["RIO.L", "GLEN.L", "AAL.L", "ANTO.L"],
    ["FRES.L", "EDV.L", "HOC.L"],
    ["CRDA.L", "ELM.L", "VSVS.L", "MNDI.L"],
    ["NG.L", "SSE.L", "CNA.L", "TEP.L", "DCC.L", "MTLN.L"],
    ["UU.L", "SVT.L", "NG.L"],
    ["VOD.L", "BT.A.L", "AAF.L"],
    ["BLND.L", "LAND.L", "SGRO.L", "LMP.L", "BBOX.L"],
    ["PHP.L", "SAFE.L", "SRE.L", "LMP.L"],
    ["BTRW.L", "PSN.L", "BWY.L", "BKG.L", "VTY.L"],
    ["TSCO.L", "SBRY.L", "MKS.L", "BME.L"],
    ["NXT.L", "MKS.L", "JD.L", "BRBY.L", "GAW.L"],
    ["KGF.L", "DNLM.L", "CURY.L", "HFD.L", "PETS.L", "BME.L"],
    ["HWDN.L", "KGF.L", "GFTU.L", "FAN.L"],
    ["INCH.L", "HFD.L", "CURY.L"],
    ["CPG.L", "WTB.L", "IHG.L", "JDW.L", "DOM.L", "GRG.L"],
    ["ENT.L", "WTB.L", "JDW.L", "IHG.L"],
    ["IAG.L", "EZJ.L", "IHG.L"],
    ["IMB.L", "BATS.L"],
    ["DGE.L", "CCH.L", "CCEP.L"],
    ["ULVR.L", "RKT.L", "HLN.L"],
    ["ABF.L", "PFD.L", "CWK.L", "TATE.L"],
    ["AZN.L", "GSK.L", "HIK.L", "HLN.L", "SN.L", "CTEC.L"],
    ["BA.L", "RR.L", "BAB.L", "MRO.L"],
    ["BBY.L", "GFRD.L", "SRP.L", "BAB.L"],
    ["HLMA.L", "SPX.L", "IMI.L", "WEIR.L", "SMIN.L", "ROR.L"],
    ["DPLM.L", "BNZL.L", "RS1.L", "RTO.L"],
    ["REL.L", "EXPN.L", "LSEG.L", "INF.L", "PSON.L", "ITRK.L"],
    ["AUTO.L", "RMV.L", "MONY.L"],
    ["SGE.L", "SCT.L", "BYIT.L", "AUTO.L", "EXPN.L"],
    ["CKN.L", "ITRK.L", "BNZL.L"],
]
PEER_COUNT = 4


def similar_companies(r, public):
    """Up to PEER_COUNT published peers: hand-kept groups first, then the same sector."""
    by_ticker = {x["ticker"]: x for x in public}
    order = []
    for group in PEER_GROUPS:
        if r["ticker"] in group:
            i = group.index(r["ticker"])
            order += group[i + 1:] + group[:i]   # rotate, so links spread across the group
    if not any(t in by_ticker for t in order):
        same = sorted(x["ticker"] for x in public if x["sector"] == r["sector"])
        if r["ticker"] in same:
            i = same.index(r["ticker"])
            order += same[i + 1:] + same[:i]
    peers = [by_ticker[t] for t in dict.fromkeys(order) if t in by_ticker and t != r["ticker"]]
    out = []
    for x in peers[:PEER_COUNT]:
        label, css = signal_for(x["value_ratio"], x.get("model_method"), x.get("yahoo_ticker") or x["ticker"])
        dy = x.get("dividend_yield")
        out.append({"name": search_name(x), "ticker": x["ticker"], "slug": slug_for(x["ticker"]),
                    "dvr": fmt_vr(x["value_ratio"]), "yield_display": f"{dy:.1%}" if dy else "—",
                    "signal_label": label, "signal_class": css})
    return out


def fmt_pct(v, decimals=2):
    if v is None: return "—"
    return f"{v * 100:.{decimals}f}%"


def fmt_change(prev, current):
    if not prev or not current or prev == current:
        return '<span class="change-flat">—</span>'
    order = ["Strong Sell", "Sell", "Fair Value", "Buy", "Strong Buy"]
    try:
        prev_i = order.index(prev)
        curr_i = order.index(current)
    except ValueError:
        return '<span class="change-flat">—</span>'
    if curr_i > prev_i:
        return f'<span class="change-up">{prev} ↑ {current}</span>'
    return f'<span class="change-down">{prev} ↓ {current}</span>'


def change_rank(prev, current):
    """Numeric delta in signal rank: positive = upgrade, negative = downgrade, 0 = flat."""
    if not prev or not current or prev == current:
        return 0
    order = ["Strong Sell", "Sell", "Fair Value", "Buy", "Strong Buy"]
    try:
        return order.index(current) - order.index(prev)
    except ValueError:
        return 0


def load_data(data_file):
    if not data_file.exists():
        sys.exit(f"ERROR: data file not found at {data_file}")
    with open(data_file, encoding="utf-8") as f:
        raw = f.read()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        for closer in ("}", "]}", "]}}", "}}"):
            try:
                data = json.loads(raw + closer)
                print(f"  WARNING: data file truncated, recovered by appending '{closer}'")
                return data
            except json.JSONDecodeError:
                continue
        sys.exit("ERROR: data file is corrupt and could not be auto-repaired. Re-run valuation.py.")


def load_held_tickers(portfolio_file):
    """Read combined_portfolio.json and return set of ticker symbols (yahoo format) currently held.

    The file may contain two concatenated JSON snapshots; take the first.
    Returns just the set of tickers - never units, P&L, entry prices, or any private detail.
    """
    if not portfolio_file.exists():
        print(f"  WARNING: portfolio file not found at {portfolio_file} - Held badges will be omitted")
        return set()
    try:
        with open(portfolio_file, encoding="utf-8") as f:
            raw = f.read()
        decoder = json.JSONDecoder()
        data, _ = decoder.raw_decode(raw)
        held = set()
        for h in data.get("holdings", []):
            # eToro holdings only - T212 is private and not represented on the public site
            if (h.get("broker") or "").lower() != "etoro":
                continue
            yahoo = (h.get("yahoo") or "").strip().upper()
            if yahoo:
                held.add(yahoo)
        print(f"  Loaded {len(held)} held tickers from portfolio file")
        return held
    except Exception as e:
        print(f"  WARNING: could not parse portfolio file ({e}) - Held badges will be omitted")
        return set()


def join_records(data):
    valuations = get_records(data, ("assumptions", "valuations"))
    watchlist = get_records(data, ("sheets", "watchlist", "objects"))
    tickers = get_records(data, ("sheets", "tickers", "objects"))
    watch_by = {(r.get("eToro Ticker") or "").strip(): r for r in watchlist}
    meta_by = {(r.get("eToro Ticker") or "").strip(): r for r in tickers}

    merged = []
    for v in valuations:
        ticker = (v.get("Ticker") or "").strip()
        if not ticker: continue
        watch = watch_by.get(ticker, {})
        meta = meta_by.get(ticker, {})
        yt = (meta.get("Yahoo Finance Ticker") or ticker).strip().upper()
        merged.append({
            "ticker": ticker,
            "yahoo_ticker": yt,
            "company": (v.get("Company") or "").strip(),
            "sector": (v.get("Sector") or "").strip(),
            "currency": (watch.get("Currency") or meta.get("Currency") or ("GBp" if (meta.get("Market") or "") == "FTSE" else "")),
            "market": meta.get("Market", ""),
            "asset_type": meta.get("Asset Type", ""),
            "beta": to_float(v.get("Beta")),
            "wacc": to_float(v.get("WACC")),
            "g1": to_float(v.get("g1 (5yr Growth)")),
            "g2": to_float(v.get("g2 (Terminal)")),
            "val_dcf": to_float(v.get("Val 1 (DCF / Banks:DDM)")),
            "val_ddm": to_float(v.get("Val 2 (DDM / Banks:P/B / AM:P/B)")),
            "val_epv": to_float(v.get("Val 3 (EPV / Fin:Earn Cap / GI:P/TB)")),
            "blended_target": to_float(v.get("Blended Target (GBP / USD)")),
            "forward_target": to_float(v.get("Forward Target")),   # recovery case (2026-10-27)
            "forward_signal_model": v.get("Forward Signal") or "",
            "investigate_model": v.get("Investigate") or "",
            "implied_growth": to_float(v.get("Implied 5yr Growth")),
            "market_expectation": v.get("Market Expectation") or "",
            "model_method": v.get("Model / Method") or "",
            "last_updated": v.get("Last Updated", ""),
            "prev_signal": v.get("Prev Signal", ""),
            "current_signal": v.get("Current Signal", ""),
            "live_price": to_float(watch.get("Live Price (Local) ¹")),
            "value_ratio": to_float(watch.get("Value Ratio")),
        })
    return merged


# Tickers excluded from the public site (decision D2, 9 Nov 2026).
# Both run on the closed-end method (NAV x (1 - CEV_DISCOUNT)), but a flat 5%
# discount misleads for these two:
# - PSH.L trades around 40% below NAV, so the method shows a Strong Buy every week.
# - III.L usually trades near or above NAV, so it would show a structural Sell.
# Revisit when the closed-end method uses each trust's own average discount.
# The methodology page states this exclusion.
EXCLUDED_TRUSTS = {"PSH.L": "Pershing Square", "III.L": "3i"}
# 2026-12-02: HOC, ITV, GRG, OXIG, ROR held back from publication after the FTSE 250
# watchlist expansion (single-model or outlier-FCF signals). Remove once reviewed.
# 2026-12-03: VTY held back. Target is a stale analyst consensus (253.8p) after the
# 30 Nov 2026 equity raise warning took the price to ~53p. Remove once the raise is done.
# 2026-12-12: kept apart from the two trusts so the methodology page can give
# each group its own reason. Names are what the page shows.
HELD_BACK = {"GRG.L": "Greggs", "HOC.L": "Hochschild", "ITV.L": "ITV",
             "OXIG.L": "Oxford Instruments", "ROR.L": "Rotork", "VTY.L": "Vistry"}
EXCLUDED_TICKERS = set(EXCLUDED_TRUSTS) | set(HELD_BACK)


# Blend overrides were removed on 9 Nov 2026: the site only ever shows the
# model's own target. blend_overrides.json is no longer read.

# A valuation older than this is not published (BEZ.L and SDR.L sat on retired
# models from 10 Oct 2026 because Yahoo stopped returning their prices).
STALE_DAYS = 7


def _parse_stamp(v):
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(str(v).strip(), fmt)
        except (TypeError, ValueError):
            continue
    return None


def is_stale(r, now=None):
    ts = _parse_stamp(r.get("last_updated"))
    if ts is None:
        return True
    return ((now or datetime.now()) - ts).days > STALE_DAYS


def filter_public(records):
    return [r for r in records
            if r.get("market") == "FTSE"
            and r.get("asset_type") == "Equity"
            and r.get("sector") != "Corp Bonds"
            and r.get("current_signal")
            and (r.get("model_method") or "").strip().lower() != "no valuation"
            and r.get("ticker") not in EXCLUDED_TICKERS
            and not is_stale(r)]


def stale_public_candidates(records):
    """Tickers that would be public but are dropped as stale (for the build log)."""
    return [r["ticker"] for r in records
            if r.get("market") == "FTSE" and r.get("asset_type") == "Equity"
            and r.get("current_signal") and r.get("ticker") not in EXCLUDED_TICKERS
            and is_stale(r)]


def _normalise_lse_to_pence(prices, yf):
    """Some London lines quote in USD, EUR or GBP rather than pence (e.g. IHG.L
    switched to USD). Convert every .L price to pence so value ratios and the
    Tracker are consistent. Added 2026-12-03."""
    fx = {}
    for t, val in list(prices.items()):
        if not t.upper().endswith(".L"):
            continue
        try:
            cur = yf.Ticker(t).fast_info.get("currency") or "GBp"
        except Exception as e:  # noqa: BLE001
            print(f"    {t}: currency check failed ({e}); assuming pence")
            continue
        if cur in ("GBp", "GBX"):
            continue
        if cur == "GBP":
            prices[t] = round(val * 100, 4)
        elif cur in ("USD", "EUR"):
            pair = f"GBP{cur}=X"
            if pair not in fx:
                h = yf.Ticker(pair).history(period="5d").dropna(subset=["Close"])
                fx[pair] = float(h["Close"].iloc[-1]) if not h.empty else None
            if not fx[pair]:
                print(f"    WARNING: {t} quoted in {cur} but no {pair} rate; price left as is")
                continue
            prices[t] = round(val / fx[pair] * 100, 4)
        else:
            print(f"    WARNING: {t} quoted in {cur}; price left as is")
            continue
        print(f"    {t}: quoted in {cur}, converted to {prices[t]:.1f}p")
    return prices


def fetch_live_prices(records, force_refresh=False):
    if not force_refresh and PRICE_CACHE_FILE.exists():
        try:
            with open(PRICE_CACHE_FILE) as f:
                cache = json.load(f)
            cached_at = datetime.fromisoformat(cache.get("cached_at", "1970-01-01"))
            age_hours = (datetime.now() - cached_at).total_seconds() / 3600
            if age_hours < PRICE_CACHE_TTL_HOURS and cache.get("pence_normalised"):
                print(f"  Using price cache (age: {age_hours:.1f} hours)")
                return cache.get("prices", {})
        except Exception as e:
            print(f"  Cache read failed: {e}, fetching fresh")

    print(f"  Fetching live prices from Yahoo Finance...")
    import yfinance as yf
    tickers = [r["yahoo_ticker"] for r in records]
    try:
        data = yf.download(tickers, period="5d", interval="1d", progress=False, auto_adjust=False, threads=True)
    except Exception as e:
        print(f"  ERROR: yfinance batch download failed: {e}")
        return {}

    prices = {}
    if not data.empty and "Close" in data.columns.get_level_values(0):
        close = data["Close"]
        # Weekends/holidays: Yahoo can add a blank last row; take each
        # ticker's last real close instead.
        latest = close.ffill().iloc[-1] if len(close) else None
        if latest is not None:
            for ticker in tickers:
                if ticker in latest.index:
                    val = latest[ticker]
                    if val is not None and val == val:
                        prices[ticker] = float(val)

    missing = [t for t in tickers if t not in prices]
    if missing:
        print(f"  Retrying {len(missing)} missed ticker(s) individually: {missing[:5]}")
        for t in missing:
            try:
                hist = yf.Ticker(t).history(period="5d")
                if not hist.empty and "Close" in hist.columns:
                    hist = hist.dropna(subset=["Close"])
                if not hist.empty and "Close" in hist.columns:
                    val = hist["Close"].iloc[-1]
                    if val is not None and val == val:
                        prices[t] = float(val)
            except Exception as e:
                print(f"    {t}: retry failed: {e}")

    prices = _normalise_lse_to_pence(prices, yf)

    try:
        with open(PRICE_CACHE_FILE, "w") as f:
            json.dump({"cached_at": datetime.now().isoformat(), "pence_normalised": True,
                       "prices": prices}, f, indent=2)
    except Exception as e:
        print(f"  Cache write failed (non-fatal): {e}")

    print(f"  Fetched {len(prices)}/{len(tickers)} live prices")
    return prices


def trailing_dividends(payments, today):
    """Dividends per share over the last year, from [(ex_date, amount), ...].

    Counts back from the latest payment, not from today: ex-dates move by a week
    or two each year, so a plain 365-day window can hold two finals or none."""
    paid = sorted((d, a) for d, a in payments if a and a > 0 and d <= today)
    if not paid or (today - paid[-1][0]).days > 365:
        return 0.0
    latest = paid[-1][0]
    return sum(a for d, a in paid if (latest - d).days < 345 and (today - d).days <= 380)


def fetch_dividend_yields(records, force_refresh=False):
    """{yahoo_ticker: yield as a fraction} from dividends actually paid.

    Not the Yield column in ftse_report.csv (pounds over pence, so BP reads
    0.04%) and not Yahoo's headline rate, which was 61p for Land Securities on
    30 Dec 2026 against 41.6p paid. Payment and price come from the same series,
    so the lines that quote in USD or EUR need no conversion."""
    cached = {}
    if DIVIDEND_CACHE_FILE.exists():
        try:
            with open(DIVIDEND_CACHE_FILE) as f:
                cache = json.load(f)
            age = datetime.now() - datetime.fromisoformat(cache["cached_at"])
            if age < timedelta(days=DIVIDEND_CACHE_TTL_DAYS):
                cached = cache.get("yields", {})
                if not force_refresh and age < timedelta(hours=PRICE_CACHE_TTL_HOURS):
                    return cached
        except Exception as e:  # noqa: BLE001
            print(f"  Dividend cache read failed: {e}")

    yields = {}
    try:
        import yfinance as yf
        tickers = [r["yahoo_ticker"] for r in records]
        now = datetime.now()
        data = yf.download(tickers, start=(now - timedelta(days=400)).strftime("%Y-%m-%d"), interval="1d",
                           progress=False, auto_adjust=False, actions=True, threads=True)
        for t in tickers:
            if ("Close", t) not in data.columns or ("Dividends", t) not in data.columns:
                continue
            close = data[("Close", t)].dropna()
            if close.empty or close.iloc[-1] <= 0:
                continue
            div = data[("Dividends", t)].dropna()
            paid = trailing_dividends([(d.date(), float(a)) for d, a in div[div > 0].items()], now.date())
            yields[t] = paid / float(close.iloc[-1])
    except Exception as e:  # noqa: BLE001
        print(f"  WARNING: dividend download failed ({e})")

    if not yields:
        print(f"  WARNING: no dividend data; using {len(cached)} yields from the last {DIVIDEND_CACHE_TTL_DAYS} days")
        return cached
    try:
        with open(DIVIDEND_CACHE_FILE, "w") as f:
            json.dump({"cached_at": datetime.now().isoformat(), "yields": yields}, f, indent=2)
    except Exception as e:  # noqa: BLE001
        print(f"  Dividend cache write failed (non-fatal): {e}")
    print(f"  Dividend yields for {sum(1 for v in yields.values() if v)}/{len(records)} stocks")
    return yields


MAX_PLAUSIBLE_YIELD = 0.15


def apply_dividend_yields(records, yields):
    """Zero and missing are both left off the page: Yahoo does not tell them apart."""
    for r in records:
        y = yields.get(r["yahoo_ticker"])
        if y and y > MAX_PLAUSIBLE_YIELD:
            print(f"  WARNING: {r['ticker']} dividend yield {y:.1%} looks wrong, left off the page")
            y = None
        r["dividend_yield"] = y or None
    return records


def apply_live_prices(records, live_prices):
    for r in records:
        live = live_prices.get(r["yahoo_ticker"])
        if live is None: continue
        r["live_price"] = live
        target = r.get("blended_target")
        if target is None or live <= 0: continue
        currency = r.get("currency", "")
        if currency in ("GBp", "GBX"):
            vr_decimal = (target * 100) / live
            vr_already_pence = target / live
            if 0.2 <= vr_decimal <= 5.0: r["value_ratio"] = vr_decimal
            elif 0.2 <= vr_already_pence <= 5.0: r["value_ratio"] = vr_already_pence
            else: r["value_ratio"] = vr_decimal
        else:
            r["value_ratio"] = target / live
    return records


def sanity_check(records):
    warnings = []
    for r in records:
        vr = r["value_ratio"]
        if vr is not None:
            if vr < 0.2: warnings.append(f"{r['ticker']}: VR {vr:.3f} implausibly low")
            if vr > 5.0: warnings.append(f"{r['ticker']}: VR {vr:.3f} implausibly high")
        if not r["company"]: warnings.append(f"{r['ticker']}: missing company name")
    return warnings


def shape_for_tracker(records, held_tickers):
    out = []
    for r in records:
        signal_label, signal_class = signal_for(r["value_ratio"], r.get("model_method"), r.get("yahoo_ticker") or r["ticker"])
        marker, marker_note = source_marker(r.get("model_method"))
        currency = r.get("currency", "")
        is_held = r["ticker"].upper() in held_tickers or r["yahoo_ticker"].upper() in held_tickers
        flags = table_flags(caution_flags(r, signal_label), signal_label)
        out.append({
            "marker": marker,
            "marker_note": marker_note,
            "flag_tag": "Caution" if flags else "",
            "flag_note": " ".join(f"{t}: {n}" for t, n in flags),
            "ticker": r["ticker"],
            "slug": slug_for(r["ticker"]),
            "company": r["company"],
            "sector": r["sector"],
            "currency": currency,
            "is_held": is_held,
            "price_raw": r["live_price"],
            "target_raw": r["blended_target"],
            "value_ratio_raw": r["value_ratio"],
            "price_display": fmt_price(r["live_price"], currency),
            "target_display": fmt_target_smart(r["blended_target"], currency, r["live_price"]),
            "value_ratio_display": fmt_vr(r["value_ratio"]),
            "signal_label": signal_label,
            "signal_class": signal_class,
            "change_display": fmt_change(r["prev_signal"], signal_label),
            "change_rank": change_rank(r["prev_signal"], signal_label),
            "prev_signal": r["prev_signal"] or "",
        })
    return out


def compute_changes(rows):
    """Identify upgrades and downgrades from prev_signal vs current signal_label."""
    order = ["Strong Sell", "Sell", "Fair Value", "Buy", "Strong Buy"]
    upgrades = []
    downgrades = []
    for r in rows:
        prev = r.get("prev_signal") or ""
        current = r.get("signal_label") or ""
        if not prev or not current or prev == current:
            continue
        try:
            prev_i = order.index(prev)
            curr_i = order.index(current)
        except ValueError:
            continue
        change = {
            "ticker": r["ticker"],
            "slug": r["slug"],
            "company": r["company"],
            "sector": r["sector"],
            "from_signal": prev,
            "to_signal": current,
            "to_signal_class": r["signal_class"],
            "is_held": r["is_held"],
            "value_ratio_display": r["value_ratio_display"],
        }
        if curr_i > prev_i:
            upgrades.append(change)
        else:
            downgrades.append(change)
    # Order both lists by company name for stable rendering
    upgrades.sort(key=lambda c: c["company"])
    downgrades.sort(key=lambda c: c["company"])
    return upgrades, downgrades


def latest_data_timestamp(records):
    stamps = [r.get("last_updated") for r in records if r.get("last_updated")]
    if not stamps: return "(unknown)"
    return max(stamps)


def is_financial_sector(sector):
    return sector in ("Banks", "General Insurance", "Life Insurance", "Asset Management",
                      "PE/Alternatives", "Capital Markets", "Financial Services")


# ── Track record strip (2026-12-12) ─────────────────────────────────────────
# Monthly portfolio returns from the eToro repo's factsheet/returns_history.csv
# (eToro API gain/monthly, the same series the Factsheet uses). Only
# percentages are shown. If the file is missing the strip is left out.
TRACK_RECORD_CSV = Path(os.environ.get(
    "TRACK_RECORD_CSV", str(ETORO_DATA_DIR.parent / "factsheet" / "returns_history.csv")))


def load_track_record(path=None):
    import csv
    p = Path(path or TRACK_RECORD_CSV)
    if not p.exists():
        print(f"  WARNING: {p} not found - track record strip left out")
        return None
    try:
        with open(p, encoding="utf-8", newline="") as f:
            rows = sorted((r["month"], float(r["return_pct"])) for r in csv.DictReader(f)
                          if r.get("month") and r.get("return_pct") not in (None, ""))
    except Exception as e:
        print(f"  WARNING: track record not read ({e}) - strip left out")
        return None
    if len(rows) < 12:
        return None
    growth = 1.0
    for _, r in rows:
        growth *= 1 + r / 100
    n = len(rows)
    first = datetime.strptime(rows[0][0], "%Y-%m")
    last = datetime.strptime(rows[-1][0], "%Y-%m")
    return {
        "total": f"{(growth - 1) * 100:+.1f}%",
        "cagr": f"{(growth ** (12 / n) - 1) * 100:+.1f}%",
        "months": n,
        "up_months": sum(1 for _, r in rows if r > 0),
        "period": f"{first:%b %Y} to {last:%b %Y}",
        "last_month": f"{last:%B %Y}",
    }


def data_as_at(records, refreshed_at):
    """Day of the newest valuation, e.g. '11 Dec 2026' (falls back to the build date)."""
    ts = _parse_stamp(latest_data_timestamp(records)) or _parse_stamp(refreshed_at[:16])
    return fmt_day(ts) if ts else refreshed_at


def render_tracker(public_records, held_tickers, refreshed_at, cache_bust="", change_label="since the last refresh"):
    rows = shape_for_tracker(public_records, held_tickers)
    rows.sort(key=lambda r: (r["sector"], r["ticker"]))
    sectors = sorted(set(r["sector"] for r in rows if r["sector"]))
    signal_counts = Counter(r["signal_label"] for r in rows)
    for sig in ("Strong Buy", "Buy", "Fair Value", "Sell", "Strong Sell"):
        signal_counts.setdefault(sig, 0)
    upgrades, downgrades = compute_changes(rows)
    held_count = sum(1 for r in rows if r["is_held"])

    # Top 5 / Bottom 5 by DVR (only rows with a real ratio)
    rated = [r for r in rows if r.get("value_ratio_raw") and r["signal_label"] != "Under offer"]
    rated_sorted = sorted(rated, key=lambda r: r["value_ratio_raw"], reverse=True)
    top_cheap = rated_sorted[:5]
    top_expensive = list(reversed(rated_sorted[-5:]))

    # Sector summary - filter to sectors with 2+ rated names, take 3 cheapest + 3 most expensive
    all_sectors = []
    for sec in sectors:
        secrows = [r for r in rated if r["sector"] == sec]
        if len(secrows) < 2: continue
        avg_dvr_num = sum(r["value_ratio_raw"] for r in secrows) / len(secrows)
        _band = _signals.raw_signal(avg_dvr_num)   # thresholds from signals.py
        tint = "buy" if _band in ("Strong Buy", "Buy") else "fair" if _band == "Fair Value" else "sell"
        all_sectors.append({
            "sector": sec,
            "count": len(secrows),
            "avg_dvr_num": avg_dvr_num,
            "avg_dvr": f"{avg_dvr_num:.2f}",
            "tint": tint,
        })
    all_sectors.sort(key=lambda s: s["avg_dvr_num"], reverse=True)
    cheap_sectors = all_sectors[:3]
    expensive_sectors = list(reversed(all_sectors[-3:]))

    body = env.get_template("tracker.html").render(
        rows=rows, sectors=sectors, signal_counts=signal_counts,
        ticker_count=len(rows), held_count=held_count,
        under_offer_count=signal_counts.get("Under offer", 0),
        upgrades=upgrades, downgrades=downgrades,
        top_cheap=top_cheap, top_expensive=top_expensive,
        cheap_sectors=cheap_sectors, expensive_sectors=expensive_sectors,
        change_label=change_label, path_prefix="/",
        data_as_at=data_as_at(public_records, refreshed_at), track=load_track_record(),
        substack_url=SUBSTACK_URL,
    )
    return env.get_template("_layout.html").render(
        page_title="Undervalued FTSE stocks: live valuations",
        page_description="Which FTSE stocks look undervalued? Target price, value ratio and signal for 135+ "
                         "UK shares, from three valuation models and refreshed weekly.",
        canonical_path="/", active="tracker", path_prefix="/",
        content=body, data_refreshed_at=refreshed_at, cache_bust=cache_bust,
        substack_url=SUBSTACK_URL,
    )


# ── Component labels, keyed on the model's method label (2026-11-09) ────────
# The JSON has three value slots (Assumptions cols I, J, K). What each slot holds
# depends on the method, so labels key on the method label, never the sector.
# A method prefix not listed here stops the build: a model change must not
# silently mislabel pages again (the April labels did this to every Fin: page).
def _pct(x, d=1):
    return f"{x * 100:.{d}f}%".replace(".0%", "%")


def _num(x):
    return f"{x:g}"


def _slot(key, comp, label, note):
    return {"key": key, "comp": comp, "label": label, "note": note}


def component_slots(method, sector=""):
    """[slot1, slot2, slot3] for the three JSON value fields, or exit on an unknown method."""
    m = str(method or "")
    g2 = _pct(MODEL["TERMINAL_GROWTH"])
    pe = _num(MODEL["PE_MULTIPLE"])
    unused = lambda k: _slot(k, None, "Not used", "Not part of this method.")
    if "+DCFfallback" in m or m.startswith("fallback"):
        dcf_note = (f"Fallback: trailing earnings × a sector cash conversion ratio, because the cash flow average "
                    f"could not be used (a negative year, or nothing left after leases). Grown {_pct(MODEL['GROWTH_5Y'])} a year for five years then {g2} for ever, "
                    f"discounted at WACC.")
    else:
        dcf_note = (f"Free cash flow to shareholders (3-year average; UK companies also deduct lease repayments due "
                    f"within a year), grown {_pct(MODEL['GROWTH_5Y'])} a year for five years then {g2} for ever, "
                    f"discounted at WACC.")
    nonfin = [
        _slot("val_dcf", "dcf", "DCF", dcf_note),
        _slot("val_ddm", "ddm", "DDM", f"Dividend × (1 + {g2}) ÷ (WACC − {g2})."),
        _slot("val_epv", "epv", "EPV",
              f"Earnings per share × {pe}. Dropped if trailing earnings are zero or negative, or if forward and "
              f"trailing earnings are more than {_num(MODEL['EPS_GUARD_HIGH'])}x apart."),
    ]
    if m.startswith(("Archetype:", "primary", "fallback", "skip")):
        return nonfin
    if m.startswith("Fin:Bank"):
        return [
            _slot("val_dcf", "book", "Book value",
                  f"Book value × justified price-to-book: 1 + (ROE − Ke) ÷ (Ke − {g2}), held between "
                  f"{_num(MODEL['PB_CLAMP_LOW'])}x and {_num(MODEL['PB_CLAMP_HIGH'])}x."),
            _slot("val_ddm", "ddm", "DDM", f"Cash dividend × (1 + {g2}) ÷ (Ke − {g2}). Buybacks excluded."),
            _slot("val_epv", "ern", "Earnings", "Earnings per share ÷ Ke."),
        ]
    if m.startswith(("Fin:GI", "Fin:Life", "Fin:AM")):
        return [
            _slot("val_dcf", None, "Book value", "Not used for insurers and asset managers: book value understates what they own."),
            _slot("val_ddm", "ddm", "DDM", f"Cash dividend × (1 + {g2}) ÷ (Ke − {g2}). Buybacks excluded."),
            _slot("val_epv", "ern", "Earnings", "Earnings per share ÷ Ke."),
        ]
    if m.startswith("Fin:DDM+EPV+RIM"):
        return [
            _slot("val_dcf", None, "Residual income",
                  f"Book value × (1 + (ROE − Ke) ÷ (Ke − {g2})). Equal weight with the other two."),
            _slot("val_ddm", "ddm", "DDM", f"Dividend × (1 + {g2}) ÷ (Ke − {g2})."),
            _slot("val_epv", "ern", "Earnings", "Trailing earnings per share ÷ Ke."),
        ]
    if m.startswith("CEV:"):
        return [
            unused("val_dcf"),
            _slot("val_ddm", None, "NAV per share", "Balance-sheet equity ÷ shares outstanding."),
            _slot("val_epv", None, "Target",
                  f"NAV less a {_pct(MODEL['CEV_DISCOUNT'])} discount."),
        ]
    if m.startswith("CM:"):
        return [unused("val_dcf"), unused("val_ddm"),
                _slot("val_epv", None, "EV / EBITDA",
                      f"(EBITDA × {_num(MODEL['CM_EV_EBITDA'])} − net debt) ÷ shares.")]
    if m.startswith("PE:"):
        return [unused("val_dcf"), unused("val_ddm"),
                _slot("val_epv", None, "Book value",
                      f"Book value × {_num(MODEL['PE_ALT_BOOK_MULTIPLE'])}.")]
    if m.startswith("Analyst Consensus"):
        if is_financial_sector(sector):
            return [
                _slot("val_dcf", None, "Book value", "Not available for this stock."),
                _slot("val_ddm", None, "DDM", "Not available for this stock."),
                _slot("val_epv", None, "Earnings", "Not available for this stock."),
            ]
        return nonfin
    sys.exit(f"ERROR: unknown method label {m!r}. Add it to component_slots() in build_site.py.")


ARCHETYPE_TEXT = {
    "Mature compounder": "steady, cash-generative businesses",
    "Mature cyclical": "businesses whose earnings move with the economy",
    "Yield anchor": "businesses valued mainly on their dividend",
    "Capex cyclical": "capital-heavy, commodity-linked businesses",
    "Restructuring": "businesses in transition",
}
FIN_TEXT = {"Bank": "Bank blend", "GI": "General insurer blend", "Life": "Life insurer blend",
            "AM": "Asset manager blend"}
COMP_NAME = {"dcf": "DCF", "ddm": "DDM", "epv": "EPV", "book": "Book", "ern": "Earnings"}


def method_plain(method):
    """Plain-English description of the method label."""
    m = str(method or "")
    w = _signals._blend_weights(m)
    order = ["book", "dcf", "ddm", "epv", "ern"]
    weights = " · ".join(f"{COMP_NAME.get(k, k.upper())} {w[k]:g}%"
                         for k in sorted(w, key=lambda k: order.index(k) if k in order else 9))
    if m.startswith("Archetype:"):
        name = m.split(":", 1)[1].split("(")[0]
        src = " (sector default)" if "[sector-default]" in m else ""
        text = f"{name} archetype{src}, for {ARCHETYPE_TEXT.get(name, 'this business type')}"
        if "+DCFcap2x" in m:
            text += f". DCF capped at {MODEL['YIELD_DCF_CAP']}x the higher of DDM and EPV"
        if "+DCFfallback" in m:
            text += ". DCF from the earnings fallback"
        return text, weights
    if m.startswith("Fin:DDM+EPV+RIM"):
        return "Financial services blend, equal weight", ""
    if m.startswith("Fin:"):
        short = m.split(":", 1)[1].split("(")[0]
        text = FIN_TEXT.get(short, "Financial blend")
        if "+Analyst" in m:
            text += ", analyst consensus used because no component survived"
        return text, weights
    if m.startswith("CEV:"):
        return f"Closed-end vehicle: NAV less {_pct(MODEL['CEV_DISCOUNT'])}", ""
    if m.startswith("CM:"):
        return f"Capital markets: {_num(MODEL['CM_EV_EBITDA'])}x EV/EBITDA", ""
    if m.startswith("PE:"):
        return f"Private equity / alternatives: book × {_num(MODEL['PE_ALT_BOOK_MULTIPLE'])}", ""
    if m.startswith("Analyst Consensus"):
        return "Analyst consensus: no model component survived for this stock", ""
    if m.startswith(("primary", "fallback", "skip")):
        return (f"Equal-weight blend, each component held within {MODEL['WINSOR_FACTOR']}x of the median", "")
    return m or "—", ""


EXPECTATION_TEXT = {
    "Prices ~no growth": "the market is pricing in almost no growth",
    "Cheap vs expectations": "cheap against the model's growth",
    "In line": "in line with the model",
    "Demanding": "a demanding expectation",
    "Priced for perfection": "priced for perfection",
}


def applied_beta(beta, sector, is_fin):
    """Beta after the model's floor and cap (WACC uses the sector floor, Ke does not)."""
    floor = MODEL["BETA_FLOOR_DEFAULT"] if is_fin else MODEL["SECTOR_BETA_FLOOR"].get(sector or "", MODEL["BETA_FLOOR_DEFAULT"])
    b = MODEL["BETA_MISSING"] if beta is None else beta
    return max(floor, min(b, MODEL["BETA_CAP"]))


def missing_reason(slot, r):
    """Why a model component has no value on this stock."""
    sector = r.get("sector") or ""
    comp = slot["comp"]
    if comp == "ddm" and sector in MODEL["SKIP_DDM_SECTORS"]:
        return "Excluded for this sector"
    if comp == "dcf" and sector in MODEL["SKIP_FALLBACK_DCF_SECTORS"]:
        return "Not usable: needs three positive cash-flow years"
    if comp in ("epv", "ern", "book") and r.get("forward_target") and r.get("blended_target") \
            and abs(r["forward_target"] - r["blended_target"]) > 1e-9:
        return "Dropped: earnings check"
    if comp == "ddm":
        return "No dividend"
    return "No data"


# ── Caution tags (decision D1, 9 Nov 2026) ─────────────────────────────────
# Same rules as signals.investigate_reasons(), recomputed at the site's live
# value ratio, then put into plain English. "1 model" and "Consensus" keep
# their own marker. The actionable Investigate list stays private.
_HINGE_NAME = {"DCF": "the cash flow model", "DDM": "the dividend model", "EPV": "the earnings model",
               "BOOK": "the book value model", "ERN": "the earnings model"}


def ratio_for(target, r):
    """Value ratio for a target on this record, same unit logic as apply_live_prices()."""
    live = r.get("live_price")
    if target is None or not live or live <= 0:
        return None
    if r.get("currency", "") in ("GBp", "GBX"):
        dec, pen = (target * 100) / live, target / live
        if 0.2 <= dec <= 5.0: return dec
        if 0.2 <= pen <= 5.0: return pen
        return dec
    return target / live


def forward_signal_site(r, site_signal):
    ft = r.get("forward_target")
    if not ft or (r.get("blended_target") and abs(ft - r["blended_target"]) < 1e-9):
        return site_signal
    return _signals.raw_signal(ratio_for(ft, r))


def _components(r):
    m = str(r.get("model_method") or "")
    keys = ("book", "ddm", "ern") if m.startswith("Fin:") else ("dcf", "ddm", "epv")
    return dict(zip(keys, (r.get("val_dcf"), r.get("val_ddm"), r.get("val_epv"))))


def caution_flags(r, site_signal):
    """[(tag, explanation)] for this record."""
    fwd = forward_signal_site(r, site_signal)
    m = re.search(r"EPS near guard \(([0-9.]+)x\)", r.get("investigate_model") or "")
    eps_ratio = float(m.group(1)) if m else None
    if str(r.get("model_method") or "").startswith(("CEV:", "CM:", "PE:")):
        eps_ratio = None   # earnings do not feed these targets
    # FCF outlier year (2026-11-16): computed in valuation.py, read from the
    # Investigate string, as the EPS flag is.
    mf = re.search(r"FCF outlier year \(([0-9.]+)x\)", r.get("investigate_model") or "")
    fcf_ratio = float(mf.group(1)) if mf else None
    # Forward target resting on one model (2026-11-23 in signals.py, shown on the
    # site from 2026-12-12). The site holds only the stored components, so it uses
    # forward_method_from(), as the dashboard and tracker do.
    fwd_method = _signals.forward_method_from(_components(r), r.get("blended_target"), r.get("forward_target"))
    reasons = _signals.investigate_reasons(site_signal, fwd, r.get("model_method"), _components(r),
                                           r.get("value_ratio"), eps_ratio=eps_ratio, fcf_ratio=fcf_ratio,
                                           forward_method=fwd_method)
    out = []
    for reason in reasons:
        if reason in ("1 model", "consensus target"):
            continue
        if reason.startswith("forward view"):
            out.append(("Forward view differs",
                        f"If consensus earnings arrive, the same model gives {fwd}."))
        elif reason == "forward rests on 1 model":
            out.append(("Forward view rests on one model",
                        f"The {fwd} forward view comes from forecast earnings alone, so nothing cross-checks it."))
        elif reason.startswith("hinges on"):
            key = reason.split()[-1]
            name = _HINGE_NAME.get(key, "one model")
            out.append((f"Rests on {COMP_NAME.get(key.lower(), key)}",
                        f"Removing {name} alone would move this stock out of {site_signal}."))
        elif reason.startswith("EPS near guard"):
            edge = MODEL["EPS_GUARD_HIGH"] if eps_ratio >= 1 else MODEL["EPS_GUARD_LOW"]
            out.append(("Earnings check borderline",
                        f"Forward earnings are {eps_ratio:.2f}x trailing, close to the {_num(edge)}x limit where "
                        f"the earnings model is dropped. A small change in forecasts could move the signal."))
        elif reason.startswith("FCF outlier year"):
            out.append(("Unusual cash flow year",
                        f"One of the three cash flow years is {fcf_ratio:.2f}x the average of the other two, "
                        f"outside the {_num(MODEL['FCF_OUTLIER_LOW'])}x to {_num(MODEL['FCF_OUTLIER_HIGH'])}x range. The DCF still uses the plain average, "
                        f"so a one-off year moves it until it drops out of the window."))
    return out


def possible_offer_note(ticker, today=None):
    """[(tag, explanation)] for a possible (not firm) offer in under_offer.json, else [].

    Ticker pages only. The signal stands, because nothing is agreed. Dropped after
    the bid deadline, so a stale entry cannot stay on the live page."""
    e = _signals.offer_for(ticker)
    if not e or e.get("status") != "possible" or not e.get("offer_price"):
        return []
    text = f"{e['bidder'].replace(' (joint)', '')} proposed {e['offer_price']:,}p a share, but have not made a firm offer."
    if e.get("pusu_deadline"):
        d = datetime.strptime(e["pusu_deadline"], "%Y-%m-%d").date()
        if d < (today or datetime.now().date()):
            print(f"  WARNING: {ticker} possible offer deadline {d} has passed; update under_offer.json")
            return []
        text += f" They have until {d.day} {d:%B %Y} to make one or walk away."
    return [("Possible offer", text + " The target is what the model says the business is worth and does not take the bid into account.")]


def table_flags(flags, site_signal):
    """Tracker-table subset (9 Nov 2026): only signals that could flip on a small
    change. 'Forward view rests on one model' shows only when that forward view
    is a Strong Buy (2026-12-12). 'Rests on X' shows on the table only for a Strong Buy; for a Strong
    Sell it usually means a small dividend, i.e. the strict lens, not fragility.
    Ticker pages show every reason."""
    keep = []
    for tag, note in flags:
        if tag in ("Earnings check borderline", "Forward view differs"):
            keep.append((tag, note))
        elif tag == "Forward view rests on one model" and "Strong Buy" in note:
            keep.append((tag, note))
        elif tag.startswith("Rests on") and site_signal == "Strong Buy":
            keep.append((tag, note))
    return keep


def load_baseline_signals(data_file, days=7):
    """Model signals from the most recent backup at least `days` old.
    Returns ({ticker: signal}, timestamp) or ({}, None) if no backup qualifies."""
    bdir = Path(data_file).parent / "backups"
    if not bdir.exists():
        return {}, None
    cutoff = datetime.now() - timedelta(days=days)
    best = None
    for f in bdir.glob("etoro_master.*.json"):
        mt = re.match(r"etoro_master\.(\d{4}-\d{2}-\d{2}-\d{4})\.json$", f.name)
        if not mt:
            continue
        ts = datetime.strptime(mt.group(1), "%Y-%m-%d-%H%M")
        if ts <= cutoff and (best is None or ts > best[0]):
            best = (ts, f)
    if not best:
        return {}, None
    try:
        with open(best[1], encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as e:
        print(f"  WARNING: baseline {best[1].name} unreadable ({e}) - using previous-run signals")
        return {}, None
    sig = {(v.get("Ticker") or "").strip(): v.get("Current Signal") or ""
           for v in get_records(data, ("assumptions", "valuations"))}
    return sig, best[0]


def fmt_day(ts):
    return f"{ts.day} {ts:%b %Y}"


def render_ticker(r, refreshed_at, is_held, cache_bust="", change_label="since the last refresh", public=()):
    signal_label, signal_class = signal_for(r["value_ratio"], r.get("model_method"), r.get("yahoo_ticker") or r["ticker"])
    marker, marker_note = source_marker(r.get("model_method"))
    currency = r.get("currency", "")
    method = r.get("model_method", "")
    is_fin = str(method).startswith(("Fin:", "CEV:", "CM:", "PE:")) or is_financial_sector(r["sector"])

    weights = _signals._blend_weights(method)
    models = []
    for slot in component_slots(method, r.get("sector", "")):
        v = r.get(slot["key"])
        if slot["label"] == "Not used":
            continue
        if slot["comp"] is None and slot["note"].startswith("Not "):
            display, weight = "Not used", ""
        elif v:
            display = fmt_target_smart(v, currency, r["live_price"])
            weight = f"{weights[slot['comp']]:g}%" if slot["comp"] in weights else ""
        else:
            display, weight = missing_reason(slot, r), ""
        models.append({"label": slot["label"], "display": display, "weight": weight, "note": slot["note"]})

    method_text, weights_text = method_plain(method)

    fwd = forward_signal_site(r, signal_label)
    forward_line = (f"If consensus earnings arrive: {fwd} "
                    f"(target {fmt_target_smart(r['forward_target'], currency, r['live_price'])})"
                    if fwd != signal_label and r.get("forward_target") else "")

    implied = ""
    if r.get("implied_growth") is not None and not is_fin:
        expect = EXPECTATION_TEXT.get(r.get("market_expectation") or "", "")
        implied = (f"Today's price assumes free cash flow grows {r['implied_growth'] * 100:.1f}% a year for five years, "
                   f"against the model's {_pct(MODEL['GROWTH_5Y'])}"
                   + (f": {expect}." if expect else "."))

    beta = r.get("beta")
    applied = applied_beta(beta, r.get("sector", ""), is_fin)
    beta_text = (f"{beta:.3f}" if beta is not None else "—")
    if beta is not None and abs(applied - beta) > 0.0005:
        beta_text = f"{beta:.3f} measured, {applied:.2f} applied"
    elif beta is None:
        beta_text = f"Not available, {applied:.2f} applied"
    m_ = str(method)
    if m_.startswith("CEV:"):
        assumptions = [("Discount to NAV", _pct(MODEL["CEV_DISCOUNT"]))]
    elif m_.startswith("CM:"):
        assumptions = [("EV / EBITDA multiple", f"{_num(MODEL['CM_EV_EBITDA'])}x")]
    elif m_.startswith("PE:"):
        assumptions = [("Book multiple", f"{_num(MODEL['PE_ALT_BOOK_MULTIPLE'])}x")]
    elif is_fin:
        assumptions = [
            ("Beta", beta_text),
            ("Cost of equity (Ke)", fmt_pct(r["wacc"], 2) if r["wacc"] else "—"),
            ("Dividend growth (DDM)", _pct(MODEL["TERMINAL_GROWTH"])),
        ]
    else:
        assumptions = [
            ("Beta", beta_text),
            ("Cost of capital (WACC)", fmt_pct(r["wacc"], 2) if r["wacc"] else "—"),
            ("Five-year growth (DCF)", _pct(r["g1"]) if r["g1"] else _pct(MODEL["GROWTH_5Y"])),
            ("Long-run growth (DCF, DDM)", _pct(r["g2"]) if r["g2"] else _pct(MODEL["TERMINAL_GROWTH"])),
            ("Earnings multiple (EPV)", f"{_num(MODEL['PE_MULTIPLE'])}x"),
        ]

    if r["prev_signal"] and signal_label and r["prev_signal"] != signal_label:
        signal_change_html = (f'Signal moved {change_label}: <strong>{r["prev_signal"]}</strong> → '
                              f'<strong>{signal_label}</strong>')
    else:
        signal_change_html = ""

    body = env.get_template("ticker.html").render(
        search_name=search_name(r), verdict=plain_verdict(r, signal_label, currency),
        yield_display=f"{r['dividend_yield']:.1%}" if r.get("dividend_yield") else "",
        peers=similar_companies(r, public),
        ticker=r["ticker"], company=r["company"], short_name=_short_name(r["company"]), sector=r["sector"],
        signal_label=signal_label, signal_class=signal_class,
        marker=marker, marker_note=marker_note,
        flags=possible_offer_note(r.get("yahoo_ticker") or r["ticker"]) + caution_flags(r, signal_label),
        value_ratio_display=fmt_vr(r["value_ratio"]),
        price_display=fmt_price(r["live_price"], currency),
        target_display=fmt_target_smart(r["blended_target"], currency, r["live_price"]),
        signal_change_html=signal_change_html,
        is_held=is_held,
        models=models, method_text=method_text, weights_text=weights_text,
        forward_line=forward_line, implied=implied, assumptions=assumptions,
        substack_url=SUBSTACK_URL,
        data_refreshed_at=refreshed_at,
    )
    return env.get_template("_layout.html").render(
        page_title=ticker_page_title(r, signal_label, currency), plain_title=True,
        page_description=ticker_page_description(r, signal_label, currency),
        canonical_path=f"/ticker/{slug_for(r['ticker'])}",
        active="", path_prefix="/", content=body, data_refreshed_at=refreshed_at, cache_bust=cache_bust,
        substack_url=SUBSTACK_URL,
    )


def methodology_context(public_count):
    """Numbers quoted on the methodology page, all read from the model."""
    M = MODEL
    arche = [(name, {k: round(v * 100) for k, v in w.items()}) for name, w in M["NONFIN_ARCHETYPE_WEIGHTS"].items()]
    defaults = {}
    for sec, arch in M["SECTOR_DEFAULT_ARCHETYPE"].items():
        defaults.setdefault(arch, []).append(sec)
    fin = [(sub, {k: round(v * 100) for k, v in w.items()}) for sub, w in M["FIN_BLEND_WEIGHTS"].items()]
    floor = sorted(M["SECTOR_BETA_FLOOR"].items())
    return {
        "M": M, "pct": _pct, "num": _num, "count": public_count,
        "archetypes": arche, "defaults": defaults, "fin_weights": fin,
        "fcf_conversion": sorted(M["FCF_CONVERSION"].items(), key=lambda kv: -kv[1]),
        "beta_floor_sectors": " and ".join(s for s, _ in floor),
        "beta_floor": _num(floor[0][1]) if floor else "",
        "em_premium": _pct(max(M["BANK_EM_PREMIUM"].values())) if M["BANK_EM_PREMIUM"] else "",
        "excluded": sorted(EXCLUDED_TICKERS),
        "excluded_trusts": [EXCLUDED_TRUSTS[t] for t in sorted(EXCLUDED_TRUSTS)],
        "held_back": sorted(HELD_BACK.values()),
        "stale_days": STALE_DAYS,
    }


def render_methodology(methodology_source_path, refreshed_at, cache_bust="", public_count=0):
    with open(methodology_source_path, encoding="utf-8") as f:
        src = f.read()
    version = check_methodology_version(src)
    inner = env.from_string(src).render(**methodology_context(public_count), version=version)
    body = f'<div class="prose-wrap prose-wide">{inner}</div>'
    return env.get_template("_layout.html").render(
        page_title="Methodology",
        page_description=f"How Daley Valuations values 135+ FTSE stocks: DCF, DDM and earnings models, "
                         f"blended by business type, with every rule and number written down.",
        canonical_path="/methodology", active="methodology", path_prefix="/",
        content=body, data_refreshed_at=refreshed_at, cache_bust=cache_bust,
        substack_url=SUBSTACK_URL,
    )


# ── Contact page (2026-12-03) ────────────────────────────────────────────────
CONTACT_EMAIL = "neil@daleyvaluations.com"
CONTACT_BODY = """<div class="prose-wrap">
<h1>Contact</h1>
<p>Questions about the models, the data, or something on the site that looks wrong? Email me at
<a href="mailto:{email}">{email}</a>. I read everything and reply when I can.</p>
<h2>What I can help with</h2>
<p>How the DCF, DDM and earnings models work, why a stock carries the signal it does, and errors
or gaps in the data. If you spot a number that looks off, tell me. That is how the models get better.</p>
<h2>What I can't do</h2>
<p>I can't give personal investment advice or tell you whether to buy or sell a stock. I am not
authorised to give advice, and nothing on this site is a recommendation.</p>
<h2>Elsewhere</h2>
<p>For discussion, comment on the articles on <a href="{substack}">Substack</a>. To follow the
portfolio these models run, see my <a href="https://www.etoro.com/people/dalkent13" rel="noopener">eToro profile</a>.
I also post on <a href="https://x.com/Dalkent13" rel="noopener">X</a>.</p>
</div>"""


def render_contact(refreshed_at, cache_bust=""):
    body = CONTACT_BODY.format(email=CONTACT_EMAIL, substack=SUBSTACK_URL)
    return env.get_template("_layout.html").render(
        page_title="Contact",
        page_description="Contact Neil Daley at Daley Valuations about the valuation models, the data or the site.",
        canonical_path="/contact", active="contact", path_prefix="/",
        content=body, data_refreshed_at=refreshed_at, cache_bust=cache_bust,
        substack_url=SUBSTACK_URL,
    )


# ── About page (2026-12-12) ──────────────────────────────────────────────────
# Credentials use the house wording: "passed all three levels of the CFA Program".
# Never name the employer here (Marketing Plan privacy rule).
def render_about(refreshed_at, cache_bust=""):
    body = env.get_template("about.html").render(track=load_track_record(), substack_url=SUBSTACK_URL)
    return env.get_template("_layout.html").render(
        page_title="About Neil Daley",
        page_description="Neil Daley: PhD, passed all three levels of the CFA Program, 20 years in credit risk "
                         "modelling. The valuation models behind Daley Valuations and the live eToro portfolio.",
        canonical_path="/about", active="about", path_prefix="/",
        content=body, data_refreshed_at=refreshed_at, cache_bust=cache_bust,
        substack_url=SUBSTACK_URL,
    )


# ── Public signal log (2026-12-03) ───────────────────────────────────────────
# Every non-preview build records the signals that went live (one snapshot per
# day, the day's last build wins) for the signal track record. Kept next to the
# master JSON in the eToro data folder, NOT in this repo, so it is never published.
SIGNAL_LOG_FILE = Path(os.environ.get("SIGNAL_LOG_FILE", str(DEFAULT_DATA_FILE.parent / "public_signal_log.csv")))
SIGNAL_LOG_COLS = ["date", "built_at", "ticker", "company", "sector", "signal", "dvr",
                   "price", "target", "currency", "model_method"]


def log_public_signals(records):
    import csv
    try:
        today = datetime.now().strftime("%Y-%m-%d")
        built = datetime.now().strftime("%Y-%m-%d %H:%M")
        kept = []
        if SIGNAL_LOG_FILE.exists():
            with open(SIGNAL_LOG_FILE, encoding="utf-8", newline="") as f:
                kept = [row for row in csv.DictReader(f) if row.get("date") != today]
        new = []
        for r in records:
            label, _ = signal_for(r["value_ratio"], r.get("model_method"), r.get("yahoo_ticker") or r["ticker"])
            new.append({"date": today, "built_at": built, "ticker": r["ticker"], "company": r["company"],
                        "sector": r["sector"], "signal": label,
                        "dvr": "" if r["value_ratio"] is None else round(r["value_ratio"], 4),
                        "price": "" if r.get("live_price") is None else r["live_price"],
                        "target": "" if r.get("blended_target") is None else r["blended_target"],
                        "currency": r.get("currency", ""), "model_method": r.get("model_method") or ""})
        tmp = SIGNAL_LOG_FILE.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=SIGNAL_LOG_COLS)
            w.writeheader(); w.writerows(kept); w.writerows(new)
        tmp.replace(SIGNAL_LOG_FILE)
        print(f"  Logged {len(new)} public signals for {today} -> {SIGNAL_LOG_FILE.name}")
    except Exception as e:
        print(f"  WARNING: signal log not written ({e}) - site build continues")


# ── 404 page (2026-12-03) ────────────────────────────────────────────────────
# Without a 404.html, Cloudflare Pages serves index.html with a 200 for any unknown
# path (e.g. /ticker/ticker/x.html), giving broken styling and duplicate pages in
# Google. Links are absolute (path_prefix "/") because this page can be served
# at any depth.
NOT_FOUND_BODY = """<div class="prose-wrap">
<h1>Page not found</h1>
<p>That page doesn't exist, or it has moved. Stocks are added to and removed from the
tracker as the models change, so an old link to a stock page can stop working.</p>
<p><a href="/">Go to the FTSE Valuation Tracker</a> to see every stock the models cover,
or read <a href="/methodology">how the models work</a>.</p>
</div>"""


def render_404(refreshed_at, cache_bust=""):
    return env.get_template("_layout.html").render(
        page_title="Page not found",
        page_description="This page does not exist on Daley Valuations.",
        canonical_path="/", active="", path_prefix="/", noindex=True,
        content=NOT_FOUND_BODY, data_refreshed_at=refreshed_at, cache_bust=cache_bust,
        substack_url=SUBSTACK_URL,
    )


# ── Investor factsheet (2026-11-16) ─────────────────────────────────────────
# The factsheet is edited by hand in Neil's Upload folder. Each build copies the
# latest desktop and mobile files in, so the site always shows the last saved
# version. Phones are sent to the mobile layout. Set FACTSHEET_DIR elsewhere
# (e.g. on the Mac). If the folder is not found the existing copies are kept.
if sys.platform == "win32":
    _DEFAULT_FACTSHEET_DIR = "C:/Users/Neil/My Drive/Upload"
else:
    _DEFAULT_FACTSHEET_DIR = str(_drive_dir() / "Upload")
FACTSHEET_DIR = Path(os.environ.get("FACTSHEET_DIR", _DEFAULT_FACTSHEET_DIR))
FACTSHEET_TITLE = "Track record and factsheet | Daley Valuations"
# Inline styles: the factsheet carries its own stylesheet, not the site's.
FACTSHEET_SITEBAR = (
    '<nav class="dv-sitebar" aria-label="Daley Valuations" style="background:#f5f1e7;color:#1a1d23;'
    'font-family:\'Inter\',-apple-system,Helvetica,Arial,sans-serif;font-size:14px;line-height:1.4;'
    'padding:10px 20px;display:flex;flex-wrap:wrap;gap:8px 20px;align-items:center;justify-content:space-between">'
    '<a href="/" style="color:#1a1d23;text-decoration:none;font-weight:600">&larr; Daley Valuations</a>'
    '<span style="display:flex;flex-wrap:wrap;gap:8px 18px;align-items:center">'
    '<a href="/" style="color:#1a1d23;text-decoration:none">Tracker</a>'
    '<a href="/about" style="color:#1a1d23;text-decoration:none">About</a>'
    '<a href="https://daleyvaluations.substack.com" rel="noopener" style="color:#1a1d23;text-decoration:none">Substack</a>'
    '<a href="https://www.etoro.com/people/dalkent13" rel="noopener" style="background:#1a1d23;color:#ffffff;'
    'text-decoration:none;font-weight:600;padding:5px 12px;border-radius:4px">Copy on eToro</a>'
    '</span></nav>'
)
FACTSHEET_FILES = (("Dalkent13_Factsheet.html", "factsheet.html"),
                   ("Dalkent13_Factsheet_mobile.html", "factsheet-mobile.html"))
_FACTSHEET_OG = (
    '<meta property="og:site_name" content="Daley Valuations">\n'
    '<meta property="og:type" content="website">\n'
    '<meta property="og:title" content="Track record: the live Daley Valuations portfolio">\n'
    '<meta property="og:description" content="Monthly returns, risk and holdings of the live eToro portfolio run on the Daley Valuations models.">\n'
    '<meta property="og:url" content="https://daleyvaluations.com/factsheet">\n'
    '<meta property="og:image" content="https://daleyvaluations.com/og-image.png">\n'
    '<meta name="twitter:card" content="summary_large_image">\n'
    '<meta name="twitter:site" content="@Dalkent13">\n'
    '<meta name="twitter:image" content="https://daleyvaluations.com/og-image.png">\n'
)
_FACTSHEET_HEAD = {
    "factsheet.html": ('<link rel="canonical" href="https://daleyvaluations.com/factsheet">\n' + _FACTSHEET_OG +
                       '<script>if (window.innerWidth < 700) location.replace("factsheet-mobile.html");</script>\n'),
    "factsheet-mobile.html": '<link rel="canonical" href="https://daleyvaluations.com/factsheet">\n' + _FACTSHEET_OG,
}


def publish_factsheet():
    for src_name, out_name in FACTSHEET_FILES:
        src = FACTSHEET_DIR / src_name
        if not src.exists():
            print(f"  WARNING: {src} not found - keeping the existing {out_name}")
            continue
        html = src.read_text(encoding="utf-8")
        html = html.replace("</head>", _FACTSHEET_HEAD[out_name] + "</head>", 1)
        # Site bar at the top, so the factsheet is not a dead end (2026-12-12)
        if "dv-sitebar" not in html:
            html = re.sub(r"(<body[^>]*>)", lambda m: m.group(1) + "\n" + FACTSHEET_SITEBAR, html, count=1)
        # One clean browser title, whatever the hand-edited file says (2026-12-12)
        html = re.sub(r"<title>.*?</title>", f"<title>{FACTSHEET_TITLE}</title>", html, count=1, flags=re.S)
        (REPO_ROOT / out_name).write_text(html, encoding="utf-8")
        print(f"  Wrote {out_name} (from {src.name})")


def render_sitemap(public_records):
    base = "https://daleyvaluations.com"
    today = datetime.now().strftime("%Y-%m-%d")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">',
        f"  <url><loc>{base}/</loc><lastmod>{today}</lastmod><priority>1.0</priority></url>",
        f"  <url><loc>{base}/methodology</loc><lastmod>{today}</lastmod><priority>0.8</priority></url>",
        f"  <url><loc>{base}/about</loc><lastmod>{today}</lastmod><priority>0.7</priority></url>",
        f"  <url><loc>{base}/factsheet</loc><lastmod>{today}</lastmod><priority>0.7</priority></url>",
        f"  <url><loc>{base}/contact</loc><lastmod>{today}</lastmod><priority>0.5</priority></url>",
    ]
    for r in public_records:
        slug = slug_for(r["ticker"])
        lines.append(f"  <url><loc>{base}/ticker/{slug}</loc><lastmod>{today}</lastmod><priority>0.6</priority></url>")
    lines.append("</urlset>")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA_FILE)
    parser.add_argument("--portfolio", type=Path, default=DEFAULT_PORTFOLIO_FILE)
    parser.add_argument("--methodology-source", type=Path, default=REPO_ROOT / "methodology_source.html")
    parser.add_argument("--no-prices", action="store_true")
    parser.add_argument("--refresh-prices", action="store_true")
    args = parser.parse_args()

    print(f"[{datetime.now().isoformat()}] Building daleyvaluations.com")
    data = load_data(args.data)
    all_records = join_records(data)
    print(f"  Joined {len(all_records)} total records")
    public = filter_public(all_records)
    print(f"  Filtered to {len(public)} FTSE equities for public site")

    stale = stale_public_candidates(all_records)
    if stale:
        print(f"  WARNING: not published, valuation older than {STALE_DAYS} days: {', '.join(stale)}")

    held_tickers = load_held_tickers(args.portfolio)

    baseline, baseline_ts = load_baseline_signals(args.data)
    if baseline_ts:
        change_label = f"since {fmt_day(baseline_ts)}"
        for r in public:
            r["prev_signal"] = baseline.get(r["ticker"], "")
        print(f"  Signal changes measured against the {baseline_ts:%Y-%m-%d %H:%M} backup")
    else:
        change_label = "since the last refresh"
        print("  WARNING: no backup 7+ days old - signal changes use the previous run")

    if not args.no_prices:
        live_prices = fetch_live_prices(public, force_refresh=args.refresh_prices)
        public = apply_live_prices(public, live_prices)
        public = apply_dividend_yields(public, fetch_dividend_yields(public, force_refresh=args.refresh_prices))

    warnings = sanity_check(public)
    if warnings:
        print(f"  WARNINGS ({len(warnings)}):")
        for w in warnings: print(f"    - {w}")
    else:
        print(f"  Sanity check passed")

    if not args.preview and not args.no_prices:
        log_public_signals(public)

    cache_bust = str(int(datetime.now().timestamp()))
    refreshed_at = datetime.now().strftime("%Y-%m-%d %H:%M") + " (live)"

    tracker_html = render_tracker(public, held_tickers, refreshed_at, cache_bust, change_label)
    out_index = REPO_ROOT / ("index_preview.html" if args.preview else "index.html")
    with open(out_index, "w", encoding="utf-8") as f:
        f.write(tracker_html)
    print(f"  Wrote {out_index.name}")

    if not args.methodology_source.exists():
        sys.exit(f"ERROR: {args.methodology_source} not found")
    if True:
        methodology_html = render_methodology(args.methodology_source, refreshed_at, cache_bust, len(public))
        with open(REPO_ROOT / "methodology.html", "w", encoding="utf-8") as f:
            f.write(methodology_html)
        print(f"  Wrote methodology.html")
        with open(REPO_ROOT / "contact.html", "w", encoding="utf-8") as f:
            f.write(render_contact(refreshed_at, cache_bust))
        print(f"  Wrote contact.html")
        with open(REPO_ROOT / "about.html", "w", encoding="utf-8") as f:
            f.write(render_about(refreshed_at, cache_bust))
        print(f"  Wrote about.html")
        with open(REPO_ROOT / "404.html", "w", encoding="utf-8") as f:
            f.write(render_404(refreshed_at, cache_bust))
        print(f"  Wrote 404.html")

    publish_factsheet()

    ticker_dir = REPO_ROOT / "ticker"
    ticker_dir.mkdir(exist_ok=True)
    count = 0
    for r in public:
        is_held = r["ticker"].upper() in held_tickers or r["yahoo_ticker"].upper() in held_tickers
        html = render_ticker(r, refreshed_at, is_held, cache_bust, change_label, public)
        out = ticker_dir / f"{slug_for(r['ticker'])}.html"
        with open(out, "w", encoding="utf-8") as f:
            f.write(html)
        count += 1
    print(f"  Wrote {count} per-ticker pages to ticker/")

    # Remove pages for tickers no longer published (stale, excluded or dropped),
    # so an old signal cannot stay reachable by URL.
    keep = {f"{slug_for(r['ticker'])}.html" for r in public}
    for old_page in sorted(ticker_dir.glob("*.html")):
        if old_page.name not in keep:
            try:
                old_page.unlink()
                print(f"  Removed unpublished page ticker/{old_page.name}")
            except OSError as e:
                print(f"  WARNING: could not remove ticker/{old_page.name} ({e})")

    if not args.preview:
        sitemap = render_sitemap(public)
        with open(REPO_ROOT / "sitemap.xml", "w", encoding="utf-8") as f:
            f.write(sitemap)
        print(f"  Wrote sitemap.xml")

    print(f"[{datetime.now().isoformat()}] Done")


if __name__ == "__main__":
    main()
