#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Aylık Otomatik Donanım Kataloğu Senkronizasyonu (0 TL, Bot Engelsiz)

Kaynak: docyx/pc-part-dataset (MIT License)
- Ticari kullanıma uygun MIT lisanslı JSON veri setinden yeni donanım modellerini çeker.
- Mevcut `assets/data/*.json` içindeki tüm ID'leri, görsel yollarını ve bölgesel alanları korur.
- Yeni parçaları projenin exact JSON şemasına dönüştürür ve kritik uyumluluk alanlarını doğrular.
- Çıktıları `catalog/*.json` altına yazar ve `manifest.json` içindeki `catalog_version` bilgisini günceller.
"""

import argparse
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DATA_DIR = os.path.join(ROOT_DIR, "assets", "data")
CATALOG_DIR = os.path.join(ROOT_DIR, "catalog")
MANIFEST_FILE = os.path.join(ROOT_DIR, "manifest.json")

DATASET_BASE_URLS = [
    "https://raw.githubusercontent.com/docyx/pc-part-dataset/master/data/json",
    "https://raw.githubusercontent.com/docyx/pc-part-dataset/main/data/json",
]

# Uygulamanın kendi repository/CDN kökü (manifest.json URL alanlarında kullanılır)
PUBLIC_BASE_URL = os.environ.get(
    "PUBLIC_BASE_URL",
    "https://raw.githubusercontent.com/frd058-dot/Tkprice/main",
).rstrip("/")


def slugify(text):
    s = str(text or "").lower().strip()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return re.sub(r"-+", "-", s).strip("-")[:72]


def norm_key(text):
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def parse_positive_float(val):
    if val is None:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val) if val > 0 else 0.0
    s = str(val).strip()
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
        parts = clean.split(".")
        if len(parts) > 2 or (len(parts) == 2 and len(parts[1]) == 3):
            clean = clean.replace(".", "")
    try:
        num = float(clean)
        return num if num > 0 else 0.0
    except ValueError:
        return 0.0


def fmt_usd(val):
    num = parse_positive_float(val)
    if num <= 0:
        return None
    return f"{num:.2f} $"


def split_brand_model(name):
    full = str(name or "").strip()
    if not full:
        return ("", "")
    parts = full.split(" ", 1)
    if len(parts) == 1:
        return (parts[0], parts[0])
    # "be quiet!" gibi iki kelimeli markalar
    lower = full.lower()
    if lower.startswith("be quiet! "):
        return ("be quiet!", full[len("be quiet! "):].strip())
    if lower.startswith("cooler master "):
        return ("Cooler Master", full[len("Cooler Master "):].strip())
    if lower.startswith("lian li "):
        return ("Lian Li", full[len("Lian Li "):].strip())
    if lower.startswith("fractal design "):
        return ("Fractal Design", full[len("Fractal Design "):].strip())
    if lower.startswith("western digital "):
        return ("Western Digital", full[len("Western Digital "):].strip())
    return (parts[0], parts[1].strip())


def load_json_list(path):
    if not os.path.exists(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        return []
    # rams.json içindeki string yorum satırları gibi map olmayan öğeleri ele
    return [item for item in data if isinstance(item, dict)]


def load_manifest():
    if not os.path.exists(MANIFEST_FILE):
        return {"schema_version": 2}
    try:
        with open(MANIFEST_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {"schema_version": 2}
    except Exception:
        return {"schema_version": 2}


def fetch_remote_json(filename, source_dir=None):
    if source_dir:
        local_path = os.path.join(source_dir, filename)
        if not os.path.exists(local_path):
            print(f"   ⚠️ Yerel kaynak bulunamadı: {local_path}")
            return []
        with open(local_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, list) else []

    last_err = None
    for base in DATASET_BASE_URLS:
        url = f"{base}/{filename}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Techlyzer-CatalogSync/1.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode("utf-8"))
                    if isinstance(data, list):
                        return data
        except Exception as e:
            last_err = e
    print(f"   ⚠️ {filename} indirilemedi: {last_err}")
    return []


def infer_cpu_socket(name):
    u = str(name or "").upper()
    if any(k in u for k in ("RYZEN 9 9", "RYZEN 7 9", "RYZEN 5 9", "RYZEN 9 8", "RYZEN 7 8", "RYZEN 5 8", "RYZEN 9 7", "RYZEN 7 7", "RYZEN 5 7")):
        return "AM5"
    if any(k in u for k in ("RYZEN 9 5", "RYZEN 7 5", "RYZEN 5 5", "RYZEN 3 5", "RYZEN 9 3", "RYZEN 7 3", "RYZEN 5 3", "RYZEN 3 3")):
        return "AM4"
    if "CORE ULTRA" in u:
        return "LGA1851"
    if any(k in u for k in ("I9-14", "I7-14", "I5-14", "I3-14", "I9-13", "I7-13", "I5-13", "I3-13", "I9-12", "I7-12", "I5-12", "I3-12")):
        return "LGA1700"
    if any(k in u for k in ("I9-11", "I7-11", "I5-11", "I9-10", "I7-10", "I5-10", "I3-10")):
        return "LGA1200"
    return ""


def map_cpu(raw):
    name = str(raw.get("name") or "").strip()
    brand, model = split_brand_model(name)
    socket = str(raw.get("socket") or "").strip() or infer_cpu_socket(name)
    cores = raw.get("core_count")
    tdp = raw.get("tdp")
    price_usd = fmt_usd(raw.get("price"))
    if not name or not socket or not isinstance(cores, (int, float)) or cores <= 0:
        return None
    if not price_usd:
        return None
    return {
        "id": slugify(name),
        "brand": brand,
        "model": model,
        "socket": socket,
        "cores": int(cores),
        "threads": int(cores) * (2 if raw.get("smt") is True else 1),
        "base_ghz": raw.get("core_clock") if isinstance(raw.get("core_clock"), (int, float)) else None,
        "boost_ghz": raw.get("boost_clock") if isinstance(raw.get("boost_clock"), (int, float)) else None,
        "tdp_w": int(tdp) if isinstance(tdp, (int, float)) and tdp > 0 else 65,
        "igpu": raw.get("graphics") or raw.get("integrated_graphics"),
        "ram": "DDR5" if socket in ("AM5", "LGA1851") else ("DDR4/DDR5" if socket == "LGA1700" else "DDR4"),
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "source": "pc-part-dataset",
    }


def map_gpu(raw):
    name = str(raw.get("name") or "").strip()
    chipset = str(raw.get("chipset") or "").strip()
    memory = raw.get("memory")
    length = raw.get("length")
    price_usd = fmt_usd(raw.get("price"))
    if not name or not chipset or not price_usd:
        return None
    brand, variant = split_brand_model(name)
    # docyx/pc-part-dataset içinde GPU modeli `chipset` alanındadır (örn. "GeForce RTX 4070 Ti");
    # `name` ise yalnızca marka + varyant olabilir (örn. "MSI Gaming Trio OC White").
    if chipset.lower() not in name.lower():
        clean_model = f"{chipset} {variant}".strip()
        full_title = f"{brand} {clean_model}".strip()
    else:
        clean_model = variant
        full_title = name
    rec_psu = 550
    u = chipset.upper()
    if any(k in u for k in ("5090", "4090")):
        rec_psu = 850
    elif any(k in u for k in ("5080", "4080", "7900 XTX", "9070 XT")):
        rec_psu = 750
    elif any(k in u for k in ("5070", "4070", "7800", "7900", "9070")):
        rec_psu = 650
    tdp = raw.get("tdp")
    return {
        "id": slugify(full_title),
        "brand": brand,
        "model": clean_model,
        "chipset": chipset,
        "vram": f"{int(memory)} GB" if isinstance(memory, (int, float)) and memory > 0 else "8 GB",
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "specs": {
            "length_mm": int(length) if isinstance(length, (int, float)) and length > 0 else None,
            "slot_thickness": raw.get("total_slot_width") or 2.0,
            "pcie_version": raw.get("interface") or "4.0",
            "recommended_psu_watt": int(rec_psu),
            "tdp_w": int(tdp) if isinstance(tdp, (int, float)) and tdp > 0 else int(rec_psu * 0.45),
            "power_pins": raw.get("external_power") or "",
        },
        "source": "pc-part-dataset",
    }


def map_motherboard(raw):
    name = str(raw.get("name") or "").strip()
    socket = str(raw.get("socket") or "").strip()
    form_factor = str(raw.get("form_factor") or "").strip()
    max_mem = raw.get("max_memory")
    mem_slots = raw.get("memory_slots")
    price_usd = fmt_usd(raw.get("price"))
    if not name or not socket or not price_usd:
        return None
    brand, model = split_brand_model(name)
    ram_type = "DDR5" if socket in ("AM5", "LGA1851") else "DDR4"
    return {
        "id": slugify(name),
        "brand": brand,
        "model": model,
        "name": name,
        "socket": socket,
        "ramType": ram_type,
        "ramSlots": int(mem_slots) if isinstance(mem_slots, (int, float)) and mem_slots > 0 else 4,
        "maxRamGb": int(max_mem) if isinstance(max_mem, (int, float)) and max_mem > 0 else 128,
        "formFactor": form_factor or "ATX",
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "source": "pc-part-dataset",
    }


def map_ram(raw):
    name = str(raw.get("name") or "").strip()
    price_usd = fmt_usd(raw.get("price"))
    speed = raw.get("speed")
    modules = raw.get("modules")
    if not name or not price_usd:
        return None
    ddr_type = "DDR4"
    speed_mts = 3200
    if isinstance(speed, list) and len(speed) >= 2:
        ddr_type = f"DDR{int(speed[0])}"
        speed_mts = int(speed[1])
    elif isinstance(speed, (int, float)) and speed > 0:
        speed_mts = int(speed)
        ddr_type = "DDR5" if speed_mts >= 4800 else "DDR4"
    cap_str = "16 GB"
    kit_type = "Single Channel"
    if isinstance(modules, list) and len(modules) >= 2:
        count, per_gb = int(modules[0]), int(modules[1])
        total = count * per_gb
        if total <= 0:
            return None
        cap_str = f"{total} GB ({count}x{per_gb})" if count > 1 else f"{total} GB"
        kit_type = "Dual Channel" if count == 2 else ("Quad Channel" if count >= 4 else "Single Channel")
    return {
        "id": slugify(name),
        "model": name,
        "capacity": cap_str,
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "specs": {
            "type": ddr_type,
            "speed_mts": speed_mts,
            "latency_cl": int(raw["cas_latency"]) if isinstance(raw.get("cas_latency"), (int, float)) else 0,
        },
        "performance": {
            "kit_type": kit_type,
        },
        "source": "pc-part-dataset",
    }


def map_psu(raw):
    name = str(raw.get("name") or "").strip()
    watt = raw.get("wattage")
    price_usd = fmt_usd(raw.get("price"))
    if not name or not isinstance(watt, (int, float)) or watt < 300 or not price_usd:
        return None
    brand, model = split_brand_model(name)
    eff = str(raw.get("efficiency") or "bronze").title()
    if not eff.startswith("80+"):
        eff = f"80+ {eff}"
    modular = str(raw.get("modular") or "Non-Modular")
    if modular.lower() == "full":
        modular = "Full-Modular"
    elif modular.lower() == "semi":
        modular = "Semi-Modular"
    elif modular.lower() in ("false", "none", "no"):
        modular = "Non-Modular"
    return {
        "id": slugify(name),
        "brand": brand,
        "model": model,
        "watt": int(watt),
        "efficiency": eff,
        "modular": modular,
        "type": str(raw.get("type") or "ATX"),
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "source": "pc-part-dataset",
    }


def map_case(raw):
    name = str(raw.get("name") or "").strip()
    price_usd = fmt_usd(raw.get("price"))
    if not name or not price_usd:
        return None
    brand, model = split_brand_model(name)
    case_type = str(raw.get("type") or "Mid Tower")
    return {
        "id": slugify(name),
        "brand": brand,
        "model": model,
        "case_type": case_type,
        "mb_support": ["ATX", "M-ATX", "ITX"] if "mid" in case_type.lower() or "full" in case_type.lower() else ["M-ATX", "ITX"],
        "color": raw.get("color") if isinstance(raw.get("color"), str) else None,
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "source": "pc-part-dataset",
    }


def map_cooler(raw):
    name = str(raw.get("name") or "").strip()
    price_usd = fmt_usd(raw.get("price"))
    if not name or not price_usd:
        return None
    brand, model = split_brand_model(name)
    size = raw.get("size")
    is_liquid = isinstance(size, (int, float)) and size >= 120
    return {
        "id": slugify(name),
        "brand": brand,
        "model": model,
        "type": "liquid" if is_liquid else "air",
        "tdpW": 300 if is_liquid else 180,
        "sockets": ["AM4", "AM5", "LGA1700", "LGA1851"],
        "fanPin": "4-pin PWM",
        "radiatorSizeMm": int(size) if is_liquid else None,
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "source": "pc-part-dataset",
    }


def map_storage(raw):
    name = str(raw.get("name") or "").strip()
    cap_gb = raw.get("capacity")
    intf = str(raw.get("interface") or "").upper()
    form = str(raw.get("form_factor") or "")
    price_usd = fmt_usd(raw.get("price"))
    if not name or not isinstance(cap_gb, (int, float)) or cap_gb < 240 or not price_usd:
        return None
    if "M.2" not in form.upper() and "NVME" not in intf and "PCIE" not in intf:
        return None
    brand, model = split_brand_model(name)
    cap_label = f"{int(cap_gb / 1000)} TB" if cap_gb >= 1000 else f"{int(cap_gb)} GB"
    return {
        "id": slugify(name),
        "brand": brand,
        "model": model,
        "capacity": cap_label,
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "specs": {
            "form_factor": form or "M.2 2280",
            "interface": raw.get("interface") or "PCIe 4.0 x4",
            "protocol": "NVMe",
        },
        "source": "pc-part-dataset",
    }


def map_monitor(raw):
    name = str(raw.get("name") or "").strip()
    res = raw.get("resolution")
    hz = raw.get("refresh_rate")
    inch = raw.get("screen_size")
    price_usd = fmt_usd(raw.get("price"))
    if not name or not isinstance(hz, (int, float)) or not isinstance(inch, (int, float)) or not price_usd:
        return None
    res_str = f"{int(res[0])}x{int(res[1])}" if isinstance(res, list) and len(res) == 2 else "1920x1080"
    brand, model = split_brand_model(name)
    return {
        "id": slugify(name),
        "brand": brand,
        "model": model,
        "resolution": res_str,
        "hz": int(hz),
        "inch": float(inch),
        "panel": str(raw.get("panel_type") or "IPS"),
        "price_usd": price_usd,
        "regions": ["USA", "EU", "TR"],
        "source": "pc-part-dataset",
    }


CATEGORY_SPECS = [
    ("cpu.json", "cpu.json", map_cpu),
    ("video-card.json", "gpus.json", map_gpu),
    ("motherboard.json", "motherboard.json", map_motherboard),
    ("memory.json", "rams.json", map_ram),
    ("power-supply.json", "psus.json", map_psu),
    ("case.json", "cases.json", map_case),
    ("cpu-cooler.json", "coolers.json", map_cooler),
    ("internal-hard-drive.json", "storages.json", map_storage),
    ("monitor.json", "monitors.json", map_monitor),
]


def merge_category(local_items, remote_raw, mapper, limit_new):
    merged = [dict(item) for item in local_items]
    by_id = {}
    by_name = {}

    for item in merged:
        item_id = str(item.get("id") or "").strip()
        if item_id:
            by_id[item_id.lower()] = item
        brand = str(item.get("brand") or "")
        model = str(item.get("name") or item.get("model") or "")
        key = norm_key(f"{brand} {model}" if brand and brand.lower() not in model.lower() else model)
        if key:
            by_name[key] = item

    # Fiyatı olan güncel kayıtları öne al
    mapped_candidates = []
    for raw in remote_raw:
        if not isinstance(raw, dict):
            continue
        mapped = mapper(raw)
        if mapped:
            mapped_candidates.append(mapped)

    # Modern soketleri (AM5, LGA1851, LGA1700) öncele
    def priority_key(item):
        sock = str(item.get("socket") or "").upper()
        if sock in ("AM5", "LGA1851"):
            return 0
        if sock == "LGA1700":
            return 1
        if sock == "AM4":
            return 2
        return 3

    mapped_candidates.sort(key=priority_key)

    # Önce mevcut kayıtların eksik USD referans fiyatını doldur
    updated_existing = 0
    new_items = []
    for cand in mapped_candidates:
        cid = cand["id"].lower()
        brand = str(cand.get("brand") or "")
        model = str(cand.get("name") or cand.get("model") or "")
        cname = norm_key(f"{brand} {model}" if brand and brand.lower() not in model.lower() else model)

        existing = by_id.get(cid) or by_name.get(cname)
        if existing is not None:
            if parse_positive_float(existing.get("price_usd")) <= 0 and cand.get("price_usd"):
                existing["price_usd"] = cand["price_usd"]
                updated_existing += 1
            continue

        if len(new_items) < limit_new:
            new_items.append(cand)
            by_id[cid] = cand
            if cname:
                by_name[cname] = cand

    merged.extend(new_items)
    return merged, len(new_items), updated_existing


def main():
    parser = argparse.ArgumentParser(description="Techlyzer aylık MIT katalog senkronizasyonu")
    parser.add_argument("--limit-per-category", type=int, default=int(os.environ.get("CATALOG_LIMIT", "120")))
    parser.add_argument("--source-dir", type=str, default=None, help="Çevrimdışı test için yerel JSON klasörü")
    parser.add_argument("--dry-run", action="store_true", help="Dosya yazmadan özet rapor üret")
    args = parser.parse_args()

    os.makedirs(CATALOG_DIR, exist_ok=True)
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    counts = {}
    catalog_files = {}
    total_added = 0
    total_price_filled = 0

    for remote_file, local_file, mapper in CATEGORY_SPECS:
        local_path = os.path.join(ASSETS_DATA_DIR, local_file)
        local_items = load_json_list(local_path)
        remote_raw = fetch_remote_json(remote_file, source_dir=args.source_dir)
        merged, added, filled = merge_category(local_items, remote_raw, mapper, max(0, args.limit_per_category))

        counts[local_file] = len(merged)
        catalog_files[local_file] = f"{PUBLIC_BASE_URL}/catalog/{local_file}"
        total_added += added
        total_price_filled += filled

        print(f"• {local_file}: yerel={len(local_items)}, kaynak={len(remote_raw)}, yeni={added}, fiyat_tamamlanan={filled}, toplam={len(merged)}")

        if not args.dry_run:
            out_path = os.path.join(CATALOG_DIR, local_file)
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump(merged, f, ensure_ascii=False, indent=2)

    # Bilgisayar/notebook/Apple/AiO kataloglarını da manifest'e dahil et (online teslimat)
    PASSTHROUGH_FILES = [
        "notebooks.json",
        "notebook_configs.json",
        "macbooks.json",
        "imacs.json",
        "mac_minis.json",
        "aio_configs.json",
        "sata_ssds.json",
        "hdds.json",
    ]
    for pf in PASSTHROUGH_FILES:
        src_path = os.path.join(ASSETS_DATA_DIR, pf)
        items = load_json_list(src_path)
        if not items:
            continue
        counts[pf] = len(items)
        catalog_files[pf] = f"{PUBLIC_BASE_URL}/catalog/{pf}"
        if not args.dry_run:
            with open(os.path.join(CATALOG_DIR, pf), "w", encoding="utf-8") as f:
                json.dump(items, f, ensure_ascii=False, indent=2)
        print(f"• {pf}: passthrough={len(items)}")

    manifest = load_manifest()
    manifest["schema_version"] = 2
    manifest["catalog_version"] = now_iso
    manifest["catalog_source"] = "docyx/pc-part-dataset (MIT License)"
    manifest["catalog_files"] = catalog_files
    manifest["catalog_counts"] = counts
    manifest.setdefault("prices_url", f"{PUBLIC_BASE_URL}/prices.json")
    manifest.setdefault("legacy_updates_url", f"{PUBLIC_BASE_URL}/updates.json")

    if not args.dry_run:
        with open(MANIFEST_FILE, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False, indent=2)
        print(f"✅ Katalog güncellendi: +{total_added} yeni ürün, {total_price_filled} eksik USD fiyatı tamamlandı -> manifest.json ({now_iso})")
    else:
        print(f"[DRY-RUN] +{total_added} yeni ürün, {total_price_filled} eksik USD fiyatı tamamlanacak.")


if __name__ == "__main__":
    main()
