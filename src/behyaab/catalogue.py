"""Deterministic synthetic electronics-shop catalogue for the demo.

The column set is a provisional stand-in based on the proposal's shop example
until the owner provides a sample of the real Excel columns.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_COUNT = 21000
DEFAULT_SEED = 1404
GRADES = ("اورجینال", "درجه یک", "اقتصادی")

# Output field -> column header in the synthetic Excel/CSV file.
HEADER_BY_FIELD = {
    "external_id": "کد کالا",
    "name": "نام قطعه",
    "part_code": "شماره قطعه",
    "category": "دسته‌بندی",
    "package": "بسته‌بندی",
    "brand": "برند",
    "grade": "کیفیت",
    "shelf": "قفسه",
    "stock": "موجودی",
    "in_stock": "موجود",
    "purchase_price": "قیمت خرید",
    "sale_price": "قیمت فروش",
    "description": "توضیحات",
}

# Importer mapping: purchase_price is restricted so public keys never see it.
MAPPING: dict[str, Any] = {
    "external_id": HEADER_BY_FIELD["external_id"],
    "columns": {
        HEADER_BY_FIELD["name"]: {"name": "name", "searchable": True},
        HEADER_BY_FIELD["part_code"]: {
            "name": "part_code",
            "type": "code",
            "searchable": True,
            "filterable": True,
        },
        HEADER_BY_FIELD["category"]: {
            "name": "category",
            "searchable": True,
            "filterable": True,
        },
        HEADER_BY_FIELD["package"]: {
            "name": "package",
            "searchable": False,
            "filterable": True,
        },
        HEADER_BY_FIELD["brand"]: {
            "name": "brand",
            "searchable": True,
            "filterable": True,
        },
        HEADER_BY_FIELD["grade"]: {
            "name": "grade",
            "searchable": False,
            "filterable": True,
        },
        HEADER_BY_FIELD["shelf"]: {
            "name": "shelf",
            "type": "code",
            "searchable": False,
            "filterable": True,
        },
        HEADER_BY_FIELD["stock"]: {
            "name": "stock",
            "type": "number",
            "searchable": False,
            "filterable": True,
        },
        HEADER_BY_FIELD["in_stock"]: {
            "name": "in_stock",
            "type": "boolean",
            "searchable": False,
            "filterable": True,
        },
        HEADER_BY_FIELD["purchase_price"]: {
            "name": "purchase_price",
            "type": "number",
            "searchable": False,
            "filterable": True,
            "restricted": True,
        },
        HEADER_BY_FIELD["sale_price"]: {
            "name": "sale_price",
            "type": "number",
            "searchable": False,
            "filterable": True,
        },
        HEADER_BY_FIELD["description"]: {"name": "description", "searchable": True},
    },
}


@dataclass(frozen=True)
class Family:
    category: str
    noun: str
    codes: tuple[str, ...]
    packages: tuple[str, ...]
    attrs: tuple[str, ...]
    brands: tuple[str, ...]
    price_range: tuple[int, int]


FAMILIES: tuple[Family, ...] = (
    Family(
        "رگولاتور",
        "رگولاتور ولتاژ خطی",
        ("78L05", "AMS1117-5.0", "LM7805", "LM7812", "LM317"),
        ("TO-92", "SOT-223", "TO-220", "SOT-23"),
        ("5 ولت", "12 ولت", "3.3 ولت", "5 ولت ۱ آمپر", "12 ولت ۱ آمپر"),
        ("ST", "TI", "ON Semi"),
        (3500, 12000),
    ),
    Family(
        "رگولاتور",
        "رگولاتور LDO",
        ("AMS1117-3.3", "AMS1117-ADJ", "XC6206P332MR", "HT7333-A", "MIC5219-5.0"),
        ("SOT-223", "SOT-23", "TO-252", "SOT-89"),
        ("3.3 ولت", "5 ولت", "قابل تنظیم", "300 میلی‌آمپر", "کم‌افت"),
        ("AMS", "XC", "HT", "MIC"),
        (2500, 15000),
    ),
    Family(
        "مبدل DC-DC",
        "مبدل کاهنده",
        ("LM2596", "MP1584EN", "XL4015", "LM2576", "LM5007"),
        ("TO-263", "ماژول SMD", "DIP-8", "SOT-23-6"),
        ("5 ولت", "12 ولت", "۵ آمپر", "۳ آمپر", "قابل تنظیم"),
        ("TI", "MPS", "XLSEMI"),
        (12000, 85000),
    ),
    Family(
        "مبدل DC-DC",
        "مبدل افزاینده",
        ("MT3608", "XL6009", "LM2577", "SX1308", "LM2587"),
        ("SOT-23-6", "ماژول SMD", "TO-263", "DIP-8"),
        ("5 ولت", "9 ولت", "12 ولت", "24 ولت", "قابل تنظیم"),
        ("XLSEMI", "MPS", "TI"),
        (12000, 90000),
    ),
    Family(
        "میکروکنترلر",
        "میکروکنترلر",
        ("ATmega328P", "ATtiny85", "PIC16F877A", "STM32F103C8T6", "STC89C52"),
        ("DIP-28", "DIP-8", "TQFP-44", "LQFP-48", "DIP-40"),
        ("8 مگاهرتز", "16 مگاهرتز", "20 مگاهرتز", "32 بیت", "8 بیت"),
        ("Microchip", "ST", "Atmel"),
        (35000, 180000),
    ),
    Family(
        "ماژول بی‌سیم",
        "ماژول بی‌سیم",
        ("ESP32-WROOM-32", "ESP8266 ESP-12F", "ESP32-C3", "HC-05", "NRF24L01"),
        ("ماژول SMD", "ماژول DIP", "برد پین‌دار", "ماژول مینی"),
        (
            "وای‌فای 2.4 گیگاهرتز",
            "بلوتوث 5.0",
            "بلوتوث کلاسیک",
            "حلقه 2.4 گیگاهرتز",
            "USB-C",
        ),
        ("Espressif", "Waveshare", "DFRobot"),
        (60000, 250000),
    ),
    Family(
        "حسگر",
        "حسگر دما و رطوبت",
        ("DHT11", "DHT22", "DS18B20", "SHT31", "LM35"),
        ("TO-92", "ماژول ۳ پین", "SMD-8", "DIP-8"),
        ("دیجیتال", "آنالوگ", "ضدآب", "۱ سیم", "دقت بالا"),
        ("Aosong", "Sensirion", "TI"),
        (25000, 160000),
    ),
    Family(
        "حسگر",
        "حسگر حرکت و محیط",
        ("MPU6050", "BMP280", "HC-SR04", "MQ-2", "GY-521"),
        ("ماژول ۸ پین", "ماژول ۴ پین", "SMD-8", "برد ۶ پین"),
        ("شتاب‌سنج", "فشار هوا", "اولتراسونیک", "گاز", "ژیروسکوپ"),
        ("Bosch", "InvenSense", "Honeywell"),
        (30000, 220000),
    ),
    Family(
        "ترانزیستور",
        "ترانزیستور",
        ("BC547", "2N2222", "BC337", "TIP31C", "TIP122"),
        ("TO-92", "TO-220", "SOT-23", "SOT-89"),
        ("NPN", "PNP", "1 آمپر", "5 آمپر", "دارلینگتون"),
        ("ON Semi", "ST", "Fairchild"),
        (800, 8000),
    ),
    Family(
        "ترانزیستور",
        "ماسفت",
        ("IRF540N", "IRFZ44N", "IRF9540N", "AO3400", "IRLZ44N"),
        ("TO-220", "D2PAK", "SOT-23", "TO-252"),
        ("N کانال", "P کانال", "30 ولت", "100 ولت", "50 آمپر"),
        ("Infineon", "ST", "IR"),
        (2500, 18000),
    ),
    Family(
        "دیود",
        "دیود",
        ("1N4007", "1N4148", "1N5819", "1N5408", "SS34"),
        ("DO-41", "DO-35", "SMA", "SMB", "DO-201"),
        ("یکسوساز", "سیگنال کوچک", "شاتکی", "۱ آمپر", "۳ آمپر"),
        ("Vishay", "ON Semi", "Diodes"),
        (500, 4500),
    ),
    Family(
        "LED",
        "دیود نورانی",
        ("LED-5MM", "LED-3MM", "LED-0805", "LED-5050", "LED-1W"),
        ("5 میلی‌متر", "3 میلی‌متر", "SMD 0805", "SMD 5050", "پاور ۱ وات"),
        ("قرمز", "سبز", "آبی", "سفید", "زرد"),
        ("Kingbright", "Cree", "Everlight"),
        (300, 6000),
    ),
    Family(
        "خازن",
        "خازن سرامیکی",
        ("CAP-CER-104", "CAP-CER-103", "CAP-CER-105", "CAP-CER-106", "CAP-CER-475"),
        ("دیسکی", "SMD 0805", "SMD 0603", "SMD 1206"),
        (
            "10 نانوفاراد",
            "100 نانوفاراد",
            "1 میکروفاراد",
            "10 میکروفاراد",
            "4.7 میکروفاراد",
        ),
        ("Murata", "Kemet", "TDK"),
        (300, 3500),
    ),
    Family(
        "خازن",
        "خازن الکترولیتی",
        ("CAP-EL-16V", "CAP-EL-25V", "CAP-EL-35V", "CAP-EL-50V", "CAP-EL-100V"),
        ("16×25 میلی‌متر", "10×16 میلی‌متر", "8×12 میلی‌متر", "5×11 میلی‌متر"),
        (
            "10 میکروفاراد",
            "47 میکروفاراد",
            "100 میکروفاراد",
            "470 میکروفاراد",
            "1000 میکروفاراد",
        ),
        ("Nichicon", "Panasonic", "Elna"),
        (500, 35000),
    ),
    Family(
        "مقاومت",
        "مقاومت",
        ("CFR-25", "CFR-50", "MFR-25", "CFR-100", "MF-50"),
        ("محوری ۱/۴ وات", "محوری ۱/۲ وات", "محوری ۱ وات", "SMD 0805"),
        ("10 کیلو اهم", "4.7 کیلو اهم", "1 کیلو اهم", "220 اهم", "1 مگا اهم"),
        ("Yageo", "TE Connectivity", "Vishay"),
        (100, 1500),
    ),
    Family(
        "القاگر",
        "القاگر",
        ("IND-100UH", "IND-10UH", "IND-220UH", "IND-47UH", "IND-1MH"),
        ("محوری", "SMD 0805", "SMD 1206", "رادیال"),
        (
            "10 میکروهانری",
            "47 میکروهانری",
            "100 میکروهانری",
            "220 میکروهانری",
            "1 میلی‌هانری",
        ),
        ("Wurth", "TDK", "Bourns"),
        (500, 12000),
    ),
    Family(
        "رله",
        "رله",
        ("SRD-05VDC", "SRD-12VDC", "JQX-15F", "G5LE-1A", "T9A"),
        ("T74", "DIP-8", "ماژول رله", "کانکتور ۵ پین"),
        ("5 ولت", "12 ولت", "24 ولت", "10 آمپر", "30 آمپر"),
        ("Songle", "Omron", "Hongfa"),
        (15000, 90000),
    ),
    Family(
        "کانکتور",
        "هدر و کانکتور",
        ("HDR-2.54", "HDR-2.50", "XH-2.54", "JST-XH", "DUPONT"),
        ("۲ پین", "۴ پین", "۶ پین", "۸ پین"),
        ("نری", "مادگی", "زاویه‌دار", "پین‌دار", "فشاری"),
        ("Molex", "TE Connectivity", "JST"),
        (300, 9000),
    ),
    Family(
        "کلید",
        "کلید",
        ("SW-PB", "SW-TOGGLE", "SW-SLIDE", "SW-TACT", "SW-ROTARY"),
        ("2 پین", "3 پین", "4 پین", "6 پین"),
        ("لحظه‌ای", "قفل‌شو", "دو حالته", "سه حالته", "گردان"),
        ("Omron", "Alps", "E-Switch"),
        (500, 15000),
    ),
    Family(
        "کریستال",
        "کریستال و اسیلاتور",
        ("CRY-16MHZ", "CRY-20MHZ", "CRY-32.768KHZ", "OSC-8MHZ", "OSC-11.0592MHZ"),
        ("HC-49S", "SMD 3225", "SMD 5032", "DIP-8"),
        (
            "16 مگاهرتز",
            "20 مگاهرتز",
            "32.768 کیلوهرتز",
            "8 مگاهرتز",
            "11.0592 مگاهرتز",
        ),
        ("Epson", "TXC", "Abracon"),
        (2000, 25000),
    ),
    Family(
        "نمایشگر",
        "نمایشگر",
        ("LCD-16X2", "LCD-20X4", "OLED-0.96", "TFT-2.4", "TM1637"),
        ("ماژول ۱۶ پین", "ماژول I2C", "ماژول SPI", "برد ۴ پین"),
        ("16×2", "20×4", "0.96 اینچ", "2.4 اینچ", "4 رقمی"),
        ("Waveshare", "DFRobot", "Winstar"),
        (18000, 280000),
    ),
    Family(
        "آی‌سی",
        "تقویت‌کننده عملیاتی",
        ("LM358", "LM324", "TL072", "NE5532", "LM393"),
        ("DIP-8", "DIP-14", "SOIC-8", "SOT-23-5"),
        ("دو کاناله", "چهار کاناله", "کم‌نویز", "مقایسه‌گر", "تک‌منبع"),
        ("TI", "ST", "ON Semi"),
        (2500, 18000),
    ),
    Family(
        "آی‌سی",
        "آی‌سی منطقی",
        ("74HC595", "74HC04", "74LS138", "CD4017", "NE555"),
        ("DIP-14", "DIP-16", "DIP-8", "SOIC-16"),
        ("شیفت رجیستر", "اینورتر", "دیکودر", "شمارنده", "تایمر"),
        ("TI", "Nexperia", "ST"),
        (2000, 15000),
    ),
    Family(
        "حافظه",
        "آی‌سی حافظه",
        ("AT24C256", "W25Q64", "24LC1025", "AT24C32", "W25Q128"),
        ("DIP-8", "SOIC-8", "TSSOP-8", "SOT-23-5"),
        (
            "EEPROM 256K",
            "فلش 64 مگابیت",
            "EEPROM 1M",
            "EEPROM 32K",
            "فلش 128 مگابیت",
        ),
        ("Microchip", "Winbond", "ST"),
        (8000, 55000),
    ),
    Family(
        "درایور",
        "درایور موتور",
        ("L298N", "L293D", "ULN2003", "A4988", "TB6612FNG"),
        ("ماژول ۱۵ پین", "DIP-16", "ماژول StepStick", "ماژول ۸ پین"),
        ("دو موتور DC", "چهار کاناله", "استپر", "PWM", "2 آمپر"),
        ("ST", "TI", "Pololu"),
        (15000, 120000),
    ),
    Family(
        "رابط",
        "مبدل سطح و رابط",
        ("MAX232", "CH340G", "CP2102", "FT232RL", "TXS0108E"),
        ("DIP-16", "SOIC-16", "QFN-28", "SSOP-20"),
        (
            "RS232",
            "USB به سریال",
            "USB به UART",
            "مبدل ۸ کاناله",
            "3.3 به 5 ولت",
        ),
        ("Maxim", "WCH", "FTDI"),
        (12000, 95000),
    ),
    Family(
        "حفاظت",
        "فیوز و حفاظت",
        ("FUSE-500MA", "FUSE-1A", "FUSE-2A", "FUSE-5A", "PTC-500MA"),
        ("شیشه‌ای 5×20", "شیشه‌ای 6×30", "SMD 1206", "رادیال"),
        (
            "500 میلی‌آمپر",
            "1 آمپر",
            "2 آمپر",
            "5 آمپر",
            "10 آمپر",
        ),
        ("Littelfuse", "Bel", "Bourns"),
        (500, 7500),
    ),
    Family(
        "برد و سیم",
        "بردبورد و سیم",
        ("BB-830", "BB-400", "WIRE-JUMPER", "PCB-PROTO", "HEADER-CABLE"),
        ("۸۳۰ نقطه‌ای", "۴۰۰ نقطه‌ای", "۶۵ رشته", "۵×۷ سانتی‌متر", "۴۰ پین"),
        ("بردبورد", "بردبورد مینی", "سیم جامپر", "برد سوراخ‌دار", "کابل هدر"),
        ("Wurth", "DFRobot", "Keyes"),
        (5000, 80000),
    ),
    Family(
        "لوازم هویه",
        "لوازم هویه",
        ("SOLDER-60-40", "FLUX-R", "DESOLDER-PUMP", "TWEEZER-ESD", "WICK-2MM"),
        ("رول ۱۰۰ گرمی", "رول ۵۰۰ گرمی", "قوطی ۵۰ گرمی", "بسته ۱۰ عددی"),
        ("سیم لحیم ۰.۸", "سیم لحیم ۱.۰", "خمیر قلع", "فلاکس", "سیم قلع‌کش"),
        ("Asahi", "Kester", "Mechanic"),
        (8000, 150000),
    ),
    Family(
        "ماژول تغذیه",
        "ماژول تغذیه و باتری",
        ("TP4056", "MINI-USB-5V", "LM2596-MOD", "AMS1117-MOD", "HOLDER-18650"),
        ("ماژول USB-C", "ماژول Type-C", "برد ۵ ولت", "ماژول با نمایشگر", "قاب ۲ عددی"),
        (
            "شارژر لیتیوم ۱ آمپر",
            "تغذیه 5 ولت",
            "تغذیه 12 ولت",
            "3.3 ولت",
            "باتری 18650",
        ),
        ("Keyes", "Waveshare", "DFRobot"),
        (8000, 65000),
    ),
)


def _family_combinations(family: Family) -> int:
    return (
        len(family.codes)
        * len(family.packages)
        * len(family.attrs)
        * len(family.brands)
        * len(GRADES)
    )


CAPACITY = min(_family_combinations(family) for family in FAMILIES) * len(FAMILIES)


def _round(value: float, step: int) -> int:
    return max(step, round(value / step) * step)


def generate_rows(
    count: int = DEFAULT_COUNT, seed: int = DEFAULT_SEED
) -> list[dict[str, Any]]:
    """Generate a deterministic list of synthetic shop items."""
    if count < 1:
        raise ValueError("count must be positive")
    if count > CAPACITY:
        raise ValueError(f"count must be at most {CAPACITY}")

    rng = random.Random(seed)
    rows: list[dict[str, Any]] = []
    for index in range(count):
        family_index = index % len(FAMILIES)
        local = index // len(FAMILIES)
        family = FAMILIES[family_index]
        code = family.codes[local % len(family.codes)]
        package = family.packages[(local // len(family.codes)) % len(family.packages)]
        attr = family.attrs[
            (local // (len(family.codes) * len(family.packages))) % len(family.attrs)
        ]
        brand = family.brands[
            (local // (len(family.codes) * len(family.packages) * len(family.attrs)))
            % len(family.brands)
        ]
        grade = GRADES[
            (
                local
                // (
                    len(family.codes)
                    * len(family.packages)
                    * len(family.attrs)
                    * len(family.brands)
                )
            )
            % len(GRADES)
        ]

        low, high = family.price_range
        grade_factor = {"اورجینال": 1.2, "درجه یک": 1.0, "اقتصادی": 0.72}[grade]
        brand_factor = 1.0 + 0.08 * family.brands.index(brand)
        purchase_price = _round(
            rng.uniform(low, high) * grade_factor * brand_factor, 100
        )
        sale_step = 1000 if purchase_price >= 5000 else 100
        sale_price = max(
            purchase_price + sale_step,
            _round(
                purchase_price
                * (rng.uniform(1.35, 1.65) + (0.05 if grade == "اورجینال" else 0)),
                sale_step,
            ),
        )
        stock = 0 if rng.random() < 0.15 else rng.randint(1, 500)
        shelf = f"{chr(ord('A') + family_index % 8)}-{rng.randint(1, 60):02d}"
        name = f"{family.noun} {attr} {code} ({package}) - {brand}"
        description = (
            f"{family.noun} {code} با مشخصه {attr}، بسته‌بندی {package}،"
            f" برند {brand} و کیفیت {grade}."
            " مناسب برای پروژه‌های الکترونیکی، تعمیرات و نمونه‌سازی."
        )

        if (
            code == "78L05"
            and package == "TO-92"
            and attr == "5 ولت"
            and brand == family.brands[0]
            and grade == GRADES[0]
        ):
            shelf, stock, purchase_price, sale_price = "B-14", 120, 4000, 6000
        elif (
            code == "AMS1117-5.0"
            and package == "SOT-223"
            and attr == "5 ولت"
            and brand == family.brands[0]
            and grade == GRADES[0]
        ):
            shelf, stock, purchase_price, sale_price = "C-03", 45, 8000, 12000

        rows.append(
            {
                "external_id": f"SKU-{index + 1:06d}",
                "name": name,
                "part_code": code,
                "category": family.category,
                "package": package,
                "brand": brand,
                "grade": grade,
                "shelf": shelf,
                "stock": stock,
                "in_stock": stock > 0,
                "purchase_price": purchase_price,
                "sale_price": sale_price,
                "description": description,
            }
        )
    return rows


def write_catalogue(path: Path, rows: list[dict[str, Any]]) -> None:
    """Write rows as CSV or XLSX (chosen by file extension)."""
    headers = list(HEADER_BY_FIELD.values())
    fields = list(HEADER_BY_FIELD)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".xlsx":
        from openpyxl import Workbook

        workbook = Workbook(write_only=True)
        sheet = workbook.create_sheet("قطعات")
        sheet.append(headers)
        for row in rows:
            sheet.append([row[field] for field in fields])
        workbook.save(path)
        return
    if path.suffix.lower() != ".csv":
        raise ValueError("output must end in .csv or .xlsx")
    with path.open("w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.writer(handle)
        writer.writerow(headers)
        for row in rows:
            writer.writerow([row[field] for field in fields])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description="Generate synthetic Behyaab shop catalogue"
    )
    parser.add_argument("--output", required=True, type=Path, help=".csv or .xlsx path")
    parser.add_argument("--mapping", type=Path, help="write importer mapping JSON here")
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args(argv)

    rows = generate_rows(args.count, args.seed)
    write_catalogue(args.output, rows)
    if args.mapping:
        args.mapping.parent.mkdir(parents=True, exist_ok=True)
        args.mapping.write_text(
            json.dumps(MAPPING, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(
        json.dumps(
            {
                "count": len(rows),
                "output": str(args.output),
                "seed": args.seed,
                "first_external_id": rows[0]["external_id"],
                "last_external_id": rows[-1]["external_id"],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
