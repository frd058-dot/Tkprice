#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Haftalık Otomatik Kur ve Bölgesel Fiyat Senkronizasyonu (0 TL, Bot Engelsiz)

Çalışma Sırası:
1. Canlı döviz kurlarını anahtarsız/resmi kaynaklardan alır:
   - Birincil: Frankfurter API (https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR,TRY)
   - Yedek: TCMB resmi XML (https://www.tcmb.gov.tr/kurlar/today.xml)
2. İsteğe bağlı `AFFILIATE_FEED_URL` tanımlıysa resmi JSON/XML ürün feed'ini anomali filtresiyle işler.
3. Feed olmayan ürünlerde geçerli eski feed fiyatlarını korur veya referans USD fiyatı × güncel kur ile
   tahmini TR/EU fiyatlarını (`source: "estimated_fx"`) hesaplar.
4. Çıktılar:
   - `prices.json` (v2 sayısal şema, bölge bazlı kaynak ve tarih bilgili)
   - `updates.json` (eski uygulama sürümleriyle %100 uyumlu, 0 fiyat içermeyen özet)
   - `manifest.json` (`prices_version`, `fx` ve istatistikler)
"""

import argparse
import json
import os
import re
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DATA_DIR = os.path.join(ROOT_DIR, "assets", "data")
CATALOG_DIR = os.path.join(ROOT_DIR, "catalog")
PRICES_FILE = os.path.join(ROOT_DIR, "prices.json")
UPDATES_FILE = os.path.join(ROOT_DIR, "updates.json")
MANIFEST_FILE = os.path.join(ROOT_DIR, "manifest.json")

FRANKFURTER_URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=EUR,TRY"
TCMB_URL = "https://www.tcmb.gov.tr/kurlar/today.xml"

PUBLIC_BASE_URL = os.environ.get(
    "PUBLIC_BASE_URL",
    "https://raw.githubusercontent.com/frd058-dot/Tkprice/main",
).rstrip("/")

# TR tahmini fiyatında %20 KDV + ~%5 dağıtım/perakende marjı (env ile TR_TAX_FACTOR=1.20 gibi özelleştirilebilir)
TR_TAX_FACTOR = float(os.environ.get("TR_TAX_FACTOR", "1.25"))
EU_TAX_FACTOR = float(os.environ.get("EU_TAX_FACTOR", "1.18"))


def parse_price_value(raw):
    if raw is None:
        return 0.0
    if isinstance(raw, (int, float)):
        return float(raw) if raw > 0 else 0.0
    s = str(raw).strip()
    if not s or "n/a" in s.lower():
        return 0.0
    clean = re.sub(r"[^0-9,\.]", "", s)
    if not clean:
        return 0.0
    if "," in clean and "." in clean:
        clean = clean.replace(".", "").replace(",", ".") if clean.index(".") < clean.index(",") else clean.replace(",", "")
    elif "," in clean:
        parts = clean.split(",")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            clean = clean.replace(",", "")
        else:
            clean = clean.replace(",", ".")
    elif "." in clean:
        # TR binlik ayırıcı (örn. "14.950" -> 14950, "1.234.567" -> 1234567)
        parts = clean.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            clean = clean.replace(".", "")
    try:
        val = float(clean)
        return val if val > 0 else 0.0
    except ValueError:
        return 0.0


def fmt_tr(amount):
    return f"₺{int(round(amount)):,}".replace(",", ".")


def fmt_usd(amount):
    return f"${amount:,.2f}".replace(".00", "")


def fmt_eur(amount):
    return f"€{amount:,.2f}".replace(".00", "")


def load_json_dict(path):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def fetch_fx_frankfurter():
    req = urllib.request.Request(FRANKFURTER_URL, headers={"User-Agent": "Techlyzer-PriceSync/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    rates = payload.get("rates") or {}
    usd_try = float(rates["TRY"])
    usd_eur = float(rates["EUR"])
    eur_try = usd_try / usd_eur if usd_eur > 0 else 0.0
    if usd_try <= 0 or usd_eur <= 0:
        raise ValueError("Geçersiz Frankfurter kuru")
    return {
        "usd_try": round(usd_try, 4),
        "usd_eur": round(usd_eur, 4),
        "eur_try": round(eur_try, 4),
        "date": str(payload.get("date") or datetime.now(timezone.utc).strftime("%Y-%m-%d")),
        "source": "frankfurter",
    }


def fetch_fx_tcmb():
    req = urllib.request.Request(TCMB_URL, headers={"User-Agent": "Techlyzer-PriceSync/1.0"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        xml_bytes = resp.read()
    root = ET.fromstring(xml_bytes)
    usd_try = 0.0
    eur_try = 0.0
    for currency in root.findall("Currency"):
        code = currency.attrib.get("CurrencyCode") or currency.attrib.get("Kod")
        selling = currency.findtext("ForexSelling") or currency.findtext("BanknoteSelling")
        if not selling:
            continue
        val = float(selling.replace(",", "."))
        if code == "USD":
            usd_try = val
        elif code == "EUR":
            eur_try = val
    if usd_try <= 0 or eur_try <= 0:
        raise ValueError("TCMB XML içinden USD/EUR okunamadı")
    usd_eur = usd_try / eur_try
    return {
        "usd_try": round(usd_try, 4),
        "usd_eur": round(usd_eur, 4),
        "eur_try": round(eur_try, 4),
        "date": str(root.attrib.get("Tarih") or datetime.now(timezone.utc).strftime("%Y-%m-%d")),
        "source": "tcmb",
    }


def fetch_live_fx(fallback_fx):
    try:
        fx = fetch_fx_frankfurter()
        print(f"✅ Canlı kur alındı (Frankfurter): 1 USD = {fx['usd_try']} TRY | 1 USD = {fx['usd_eur']} EUR")
        return fx
    except Exception as e:
        print(f"⚠️ Frankfurter hatası: {e}")

    try:
        fx = fetch_fx_tcmb()
        print(f"✅ Canlı kur alındı (TCMB): 1 USD = {fx['usd_try']} TRY | 1 EUR = {fx['eur_try']} TRY")
        return fx
    except Exception as e:
        print(f"⚠️ TCMB hatası: {e}")

    if isinstance(fallback_fx, dict) and float(fallback_fx.get("usd_try", 0)) > 0:
        print(f"↪ Önceki kur korundu: 1 USD = {fallback_fx['usd_try']} TRY")
        return fallback_fx

    print("↪ Varsayılan güvenli kur kullanılıyor (offline mod).")
    return {
        "usd_try": 36.5,
        "usd_eur": 0.92,
        "eur_try": 39.67,
        "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "source": "fallback",
    }


def is_sane_price(new_val, old_val):
    if new_val <= 0:
        return False
    if old_val > 0 and (new_val < old_val * 0.4 or new_val > old_val * 2.5):
        return False
    return True


def fetch_affiliate_feed():
    """Onaylı affiliate/partner JSON feed URL'i varsa (AFFILIATE_FEED_URL) okur."""
    feed_url = os.environ.get("AFFILIATE_FEED_URL", "").strip()
    if not feed_url:
        return {}
    try:
        req = urllib.request.Request(feed_url, headers={"User-Agent": "Techlyzer-PriceSync/1.0"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if isinstance(payload, dict):
            return payload
    except Exception as e:
        print(f"⚠️ AFFILIATE_FEED_URL okunamadı: {e}")
    return {}


def load_all_products():
    """Önce catalog/*.json (varsa), kalan kategoriler için assets/data/*.json okur."""
    merged = {}
    filenames = set()
    if os.path.isdir(ASSETS_DATA_DIR):
        filenames.update(f for f in os.listdir(ASSETS_DATA_DIR) if f.endswith(".json") and f != "fix_issues.json")
    if os.path.isdir(CATALOG_DIR):
        filenames.update(f for f in os.listdir(CATALOG_DIR) if f.endswith(".json"))

    for filename in sorted(filenames):
        catalog_path = os.path.join(CATALOG_DIR, filename)
        asset_path = os.path.join(ASSETS_DATA_DIR, filename)
        path = catalog_path if os.path.exists(catalog_path) else asset_path
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            print(f"⚠️ {path} okunamadı: {e}")
            continue
        if not isinstance(data, list):
            continue
        for item in data:
            if not isinstance(item, dict):
                continue
            item_id = item.get("id")
            if not item_id:
                continue
            merged[str(item_id)] = item
    return merged


def main():
    parser = argparse.ArgumentParser(description="Techlyzer haftalık kur & bölgesel fiyat senkronizasyonu")
    parser.add_argument("--dry-run", action="store_true", help="Dosya yazmadan test et")
    parser.add_argument("--offline-fx", action="store_true", help="Ağ çağrısı yapmadan mevcut kuru kullan")
    args = parser.parse_args()

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    short_ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    manifest = load_json_dict(MANIFEST_FILE)
    existing_prices = (load_json_dict(PRICES_FILE).get("items") or {})
    affiliate_feed = {} if args.offline_fx else fetch_affiliate_feed()

    if args.offline_fx:
        fx = manifest.get("fx") or {
            "usd_try": 36.5,
            "usd_eur": 0.92,
            "eur_try": 39.67,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"),
            "source": "offline",
        }
    else:
        fx = fetch_live_fx(manifest.get("fx"))

    products = load_all_products()
    usd_try = float(fx["usd_try"])
    usd_eur = float(fx["usd_eur"])

    new_prices_items = {}
    legacy_updates = {}
    feed_count = 0
    estimated_count = 0

    for item_id, prod in products.items():
        prev_entry = existing_prices.get(item_id) if isinstance(existing_prices.get(item_id), dict) else {}
        feed_entry = affiliate_feed.get(item_id) if isinstance(affiliate_feed.get(item_id), dict) else {}

        cat_usd = parse_price_value(prod.get("price_usd") or prod.get("priceUsd"))
        cat_eur = parse_price_value(prod.get("price_eur") or prod.get("priceEur"))
        cat_tr = parse_price_value(prod.get("price_tr") or prod.get("priceTr"))

        regions_out = {}

        # USA
        prev_usa = prev_entry.get("usa") if isinstance(prev_entry.get("usa"), dict) else {}
        feed_usa_val = parse_price_value(feed_entry.get("usa_price") or feed_entry.get("price_usd"))
        if is_sane_price(feed_usa_val, parse_price_value(prev_usa.get("price"))):
            regions_out["usa"] = {
                "price": round(feed_usa_val, 2),
                "currency": "USD",
                "in_stock": bool(feed_entry.get("in_stock", True)),
                "source": "feed",
                "updated_at": now_iso,
            }
            if feed_entry.get("url"):
                regions_out["usa"]["url"] = feed_entry["url"]
            feed_count += 1
        elif prev_usa.get("source") == "feed" and parse_price_value(prev_usa.get("price")) > 0:
            regions_out["usa"] = prev_usa
        elif cat_usd > 0:
            regions_out["usa"] = {
                "price": round(cat_usd, 2),
                "currency": "USD",
                "source": "catalog",
                "updated_at": now_iso,
            }

        # EU
        prev_eu = prev_entry.get("eu") if isinstance(prev_entry.get("eu"), dict) else {}
        feed_eu_val = parse_price_value(feed_entry.get("eu_price") or feed_entry.get("price_eur"))
        if is_sane_price(feed_eu_val, parse_price_value(prev_eu.get("price"))):
            regions_out["eu"] = {
                "price": round(feed_eu_val, 2),
                "currency": "EUR",
                "in_stock": bool(feed_entry.get("in_stock", True)),
                "source": "feed",
                "updated_at": now_iso,
            }
            feed_count += 1
        elif prev_eu.get("source") == "feed" and parse_price_value(prev_eu.get("price")) > 0:
            regions_out["eu"] = prev_eu
        elif cat_eur > 0:
            regions_out["eu"] = {
                "price": round(cat_eur, 2),
                "currency": "EUR",
                "source": "catalog",
                "updated_at": now_iso,
            }
        elif cat_usd > 0 and usd_eur > 0:
            regions_out["eu"] = {
                "price": round(cat_usd * usd_eur * EU_TAX_FACTOR, 2),
                "currency": "EUR",
                "source": "estimated_fx",
                "updated_at": now_iso,
            }
            estimated_count += 1

        # TR: Önce canlı feed; yoksa eski/düşük kalmış katalog TL fiyatı yerine güncel USD*kur*vergi tabanını kullan
        prev_tr = prev_entry.get("tr") if isinstance(prev_entry.get("tr"), dict) else {}
        feed_tr_val = parse_price_value(feed_entry.get("tr_price") or feed_entry.get("price_tr"))
        fx_tr_val = round(cat_usd * usd_try * TR_TAX_FACTOR) if (cat_usd > 0 and usd_try > 0) else 0
        if is_sane_price(feed_tr_val, parse_price_value(prev_tr.get("price"))):
            regions_out["tr"] = {
                "price": round(feed_tr_val),
                "currency": "TRY",
                "in_stock": bool(feed_entry.get("in_stock", True)),
                "source": "feed",
                "updated_at": now_iso,
            }
            if feed_entry.get("url"):
                regions_out["tr"]["url"] = feed_entry["url"]
            feed_count += 1
        elif prev_tr.get("source") == "feed" and parse_price_value(prev_tr.get("price")) > 0:
            regions_out["tr"] = prev_tr
        elif fx_tr_val > 0 and (cat_tr <= 0 or cat_tr < fx_tr_val * 0.95):
            # Eski JSON'lardaki eski kur (33-42 TL) kaynaklı düşük fiyatları güncel kurla yenile
            regions_out["tr"] = {
                "price": fx_tr_val,
                "currency": "TRY",
                "source": "estimated_fx",
                "updated_at": now_iso,
            }
            estimated_count += 1
        elif cat_tr > 0:
            regions_out["tr"] = {
                "price": round(cat_tr),
                "currency": "TRY",
                "source": "catalog",
                "updated_at": now_iso,
            }

        if not regions_out:
            continue

        new_prices_items[item_id] = regions_out

        # Geriye dönük uyumlu updates.json (asla 0 fiyat içermez)
        leg = {
            "name": str(prod.get("name") or prod.get("model") or item_id),
            "last_updated": short_ts,
        }
        if "tr" in regions_out:
            leg["price_tr"] = fmt_tr(regions_out["tr"]["price"])
            leg["source_tr"] = regions_out["tr"]["source"]
        if "usa" in regions_out:
            leg["price_usd"] = fmt_usd(regions_out["usa"]["price"])
        if "eu" in regions_out:
            leg["price_eur"] = fmt_eur(regions_out["eu"]["price"])
        legacy_updates[item_id] = leg

    prices_payload = {
        "schema_version": 2,
        "updated_at": now_iso,
        "fx": fx,
        "items": new_prices_items,
    }

    manifest["schema_version"] = 2
    manifest["prices_version"] = now_iso
    manifest["prices_updated_at"] = now_iso
    manifest["fx"] = fx
    manifest["prices_url"] = f"{PUBLIC_BASE_URL}/prices.json"
    manifest["legacy_updates_url"] = f"{PUBLIC_BASE_URL}/updates.json"
    manifest["prices_count"] = len(new_prices_items)

    if not args.dry_run:
        with open(PRICES_FILE, "w", encoding="utf-8") as f:
            json.dump(prices_payload, f, ensure_ascii=False, separators=(",", ":"))
        with open(UPDATES_FILE, "w", encoding="utf-8") as f:
            json.dump(legacy_updates, f, ensure_ascii=False, indent=2)
        with open(MANIFEST_FILE, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        print(f"✅ prices.json ({len(new_prices_items)} ürün, feed={feed_count}, tahmini_fx={estimated_count}), updates.json ve manifest.json yazıldı.")
    else:
        print(f"[DRY-RUN] {len(new_prices_items)} ürün hazır (feed={feed_count}, tahmini_fx={estimated_count}).")


if __name__ == "__main__":
    main()
