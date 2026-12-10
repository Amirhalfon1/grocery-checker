"""Chain adapters. Each exposes CHAIN_ID, NAME, fetch_stores(), fetch_prices(store_id), fetch_promos(store_id)."""
from grocery_checker.chains import carrefour, hazi_hinam, shufersal, super_pharm, victory
from grocery_checker.chains.generic import BinaChain, LaibcatalogChain
from grocery_checker.chains.publishedprices import (
    cofix, dor_alon, fresh_market, keshet, osher_ad, politzer, rami_levy, salach_dabach, stop_market,
    super_yuda, tiv_taam, yellow, yohananof,
)

_BINA = [  # <prefix>.binaprojects.com
    ("bareket", "7290875100001", "סופר ברקת", "superbareket"),
    ("good_pharm", "7290058197699", "גוד פארם", "goodpharm"),
    ("king_store", "7290058108879", "קינג סטור", "kingstore"),
    ("city_market", "7290058288526", "סיטי מרקט", "citymarketkiryatgat"),
    ("city_market_ono", "5359000000000", "סיטי מרקט קרית אונו", "citymarketkiryatono"),
    ("maayan2000", "7290058159628", "מעיין 2000", "maayan2000"),
    ("meshnat_yosef", "5144744100001", "משנת יוסף / קיטי", "ktshivuk"),
    ("shefa_birkat", "7290058134977", "שפע ברכת השם", "shefabirkathashem"),
    ("shuk_hayir", "7290058148776", "שוק העיר", "shuk-hayir"),
    ("super_sapir", "7290058156016", "סופר ספיר / נטו חיסכון", "supersapir"),
    ("zol_vebegadol", "7290058173198", "זול ובגדול", "zolvebegadol"),
]

CHAINS = {
    "osher_ad": osher_ad,
    "victory": victory,
    "yohananof": yohananof,
    "hazi_hinam": hazi_hinam,
    "rami_levy": rami_levy,
    "super_pharm": super_pharm,
    "shufersal": shufersal,
    "carrefour": carrefour,
    "dor_alon": dor_alon,
    "tiv_taam": tiv_taam,
    "keshet": keshet,
    "stop_market": stop_market,
    "politzer": politzer,
    "fresh_market": fresh_market,
    "cofix": cofix,
    "mahsani_hashuk": LaibcatalogChain("mahsani_hashuk", "7290661400001", "מחסני השוק"),
    "het_cohen": LaibcatalogChain("het_cohen", "7290455000004", "ח. כהן"),
    **{key: BinaChain(key, cid, name, prefix) for key, cid, name, prefix in _BINA},
    "yellow": yellow,
    "salach_dabach": salach_dabach,
    "super_yuda": super_yuda,
}

# Chains that need a password in data/credentials.json are opt-in; everything else is on by default.
DEFAULT_CHAINS = [k for k, c in CHAINS.items() if not getattr(c, "needs_password", False)]
