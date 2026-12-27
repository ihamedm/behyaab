"""Build the synthetic Persian retrieval question set (P4.1).

Usage:
    PYTHONPATH=src python benchmarks/generate_question_set.py

Outputs (deterministic):
    benchmarks/data/retrieval_questions.json
    benchmarks/data/business_listings.json

All data is synthetic. Questions have binary gold results and are split
stratified by domain into dev and test.
"""

from __future__ import annotations

import hashlib
import json
import random
import re
from pathlib import Path
from typing import Any

from behyaab.catalogue import FAMILIES, generate_rows

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "benchmarks" / "data"
QUESTIONS_PATH = DATA_DIR / "retrieval_questions.json"
LISTINGS_PATH = DATA_DIR / "business_listings.json"
PACKAGE_LISTINGS_PATH = ROOT / "src" / "behyaab" / "data" / "business_listings.json"
VARIANTS_PATH = DATA_DIR / "retrieval_variants.json"

SEED = 1404
QUESTIONS_PER_DOMAIN = 120
VARIANT_STYLES = ("formal", "colloquial", "finglish", "typo", "zwnj")

FINGLISH = {
    "آرایشگاه": "arayeshgah",
    "آموزشگاه": "amuzeshgah",
    "آمپر": "amper",
    "آنالوگ": "analog",
    "آیلتس": "ielts",
    "آی‌سی": "ic",
    "اجاره": "ejare",
    "ارائه": "araye",
    "ارتودنسی": "orthodontsi",
    "اسیلاتور": "oscillator",
    "اطفال": "atfal",
    "افزاینده": "afzayande",
    "اقتصادی": "eghtesadi",
    "القاگر": "alghagar",
    "الکترولیتی": "electroliti",
    "امام": "emam",
    "املاک": "amlak",
    "انجام": "anjam",
    "انگلیسی": "engilisi",
    "اهم": "ohm",
    "اورجینال": "orginal",
    "ایمپلنت": "implant",
    "اینورتر": "inverter",
    "اینچ": "inch",
    "با": "ba",
    "باتری": "batri",
    "بازار": "bazar",
    "باشگاه": "bashgah",
    "بدنسازی": "badansazi",
    "بدون": "bedoone",
    "برای": "baraye",
    "برد": "bord",
    "بردبورد": "bordbord",
    "برق‌رسانی": "barqresani",
    "برند": "brand",
    "بسته": "baste",
    "بسته‌بندی": "bastebandi",
    "بلوار": "bolvar",
    "بلوتوث": "bluetooth",
    "به": "be",
    "بهترین": "behtarin",
    "بیت": "bit",
    "بی‌سیم": "bisim",
    "تازه": "taze",
    "تخصصی": "takhassosi",
    "ترانزیستور": "transistor",
    "ترمیم": "tarmim",
    "تعمیر": "tamir",
    "تعمیرگاه": "tamirgah",
    "تغذیه": "taghziye",
    "تقویت‌کننده": "taghvitkonande",
    "تنظیم": "tanzim",
    "تولد": "tavallod",
    "تک‌منبع": "takmanba",
    "جامپر": "jumper",
    "جایی": "jayi",
    "جرم‌گیری": "jarmgiri",
    "حافظه": "hafeze",
    "حالته": "halate",
    "حرکت": "harakat",
    "حسگر": "sensor",
    "حفاظت": "hefazat",
    "حلقه": "halghe",
    "خازن": "khazen",
    "خانگی": "khanegi",
    "خدمات": "khadamat",
    "خرید": "kharid",
    "خشک": "khoshk",
    "خصوصی": "khostsi",
    "خطی": "khati",
    "خمیر": "khamir",
    "خوب": "khub",
    "خودرو": "khodro",
    "خون": "khun",
    "خیابان": "khiyaban",
    "دارد": "dare",
    "دارلینگتون": "darlingtone",
    "دارم": "daram",
    "داروخانه": "darukhane",
    "داروی": "daruye",
    "دانشگاه": "daneshgah",
    "در": "dar",
    "درایور": "driver",
    "درجه": "daraje",
    "دریایی": "daryayi",
    "دما": "dama",
    "دنبال": "donbale",
    "دندان": "dandan",
    "دندانپزشکی": "dandanpezeshki",
    "دو": "do",
    "دیود": "diod",
    "دیکودر": "decoder",
    "رابط": "rabet",
    "رادیال": "radial",
    "رستوران": "restoran",
    "رطوبت": "rotubat",
    "رله": "rele",
    "رنگ": "rang",
    "رهن": "rahn",
    "روغن‌کشی": "rowghankeshi",
    "رول": "rol",
    "رگولاتور": "regulator",
    "زبان": "zaban",
    "زرد": "zard",
    "سالانه": "salane",
    "سانتی‌متر": "santimeter",
    "سبز": "sabz",
    "سبوس‌دار": "saboosdar",
    "سرد": "sard",
    "سرمایه‌گذاری": "sarmayegozari",
    "سرویس": "servis",
    "سریال": "serial",
    "سطح": "sath",
    "سنتی": "sonnati",
    "سوراخ‌دار": "surkhdar",
    "سیم": "sim",
    "سیگنال": "signal",
    "شارژر": "charger",
    "شتاب‌سنج": "shetabsanj",
    "شمارنده": "shomarande",
    "شمالی": "shomali",
    "شنا": "shena",
    "شهر": "shahr",
    "شهرک": "shahrak",
    "شیرینی": "shirini",
    "شیشه‌ای": "shishei",
    "صبحانه": "sobhane",
    "صنعتی": "sanati",
    "ضدآب": "zedab",
    "ظرفشویی": "zarfshuyi",
    "عصب‌کشی": "asabkeshi",
    "عملیاتی": "amaliyati",
    "عمومی": "omumi",
    "عیب‌یابی": "eybyabi",
    "عید": "eid",
    "غذا": "ghaza",
    "غذای": "ghazaye",
    "غرب": "gharb",
    "فروش": "forush",
    "فشار": "feshar",
    "فضای": "fazaye",
    "فلاکس": "flux",
    "فلش": "flash",
    "فیوز": "fuse",
    "قابل": "ghabel",
    "قطعه": "ghatee",
    "قلب": "ghalb",
    "قلع": "ghal",
    "قهوه": "ghahve",
    "قوطی": "ghuti",
    "لباسشویی": "lebasshuyi",
    "لحیم": "lahim",
    "لوازم": "lavazem",
    "لیتیوم": "lithium",
    "ماسفت": "mosfet",
    "ماشین": "mashin",
    "مانیکور": "manicure",
    "ماژول": "module",
    "مبدل": "mobaddel",
    "محله": "mahalle",
    "محوری": "mehvari",
    "محیط": "mohit",
    "مربی": "morabi",
    "مرکز": "markaz",
    "مشاور": "moshayer",
    "مشاوره": "moshayere",
    "مشخصه": "moshakhkhas",
    "مطب": "matab",
    "مقاومت": "moghavemat",
    "ملک": "melk",
    "منطقی": "manteghi",
    "مو": "mu",
    "موتور": "motor",
    "موسیقی": "musighi",
    "مکمل": "mokammel",
    "مگابیت": "megabit",
    "مگاهرتز": "megahertz",
    "میلی‌آمپر": "miliamper",
    "میلی‌متر": "milimeter",
    "میلی‌هانری": "milihenry",
    "مینی": "mini",
    "میکاپ": "makeup",
    "میکروفاراد": "microfarad",
    "میکروهانری": "microhenry",
    "میکروکنترلر": "microcontroller",
    "می‌توانم": "mitoonam",
    "می‌دهد": "mide",
    "می‌شود": "mishe",
    "ناحیه": "nahiye",
    "نان": "nan",
    "نزدیک": "nazdik",
    "نسخه": "noskhe",
    "نقطه‌ای": "noghtei",
    "نمایشگر": "namayeshgar",
    "نوار": "navar",
    "نورانی": "nurani",
    "نوشیدنی": "nushidani",
    "نیاز": "niyaz",
    "هدر": "header",
    "هستم": "hastam",
    "هوا": "hava",
    "هوازی": "havazi",
    "هویه": "hoye",
    "و": "va",
    "وات": "vat",
    "ورزشی": "varzeshi",
    "ولت": "volt",
    "ولتاژ": "voltage",
    "ویزیت": "vizit",
    "پانسمان": "panseman",
    "پاور": "power",
    "پزشک": "pezeshk",
    "پوست": "pust",
    "پیدا": "peyda",
    "پین": "pin",
    "پین‌دار": "pindar",
    "چهار": "chahar",
    "چکاپ": "checkup",
    "کار": "kar",
    "کافه": "kafe",
    "کالای": "kalaye",
    "کاناله": "kanale",
    "کانکتور": "connector",
    "کاهنده": "kahende",
    "کباب": "kabab",
    "کجا": "koja",
    "کد": "kod",
    "کدام": "kodam",
    "کراتین": "keratin",
    "کریستال": "crystal",
    "کلاس": "kelas",
    "کلاسیک": "classic",
    "کلید": "kelid",
    "کم‌افت": "kamof",
    "کنترل": "control",
    "کنم": "konam",
    "کنکور": "konkoor",
    "که": "ke",
    "کولر": "cooler",
    "کوچک": "kuchak",
    "کوی": "kuy",
    "کیفیت": "keyfiat",
    "کیلو": "kilo",
    "کیلوهرتز": "kilohertz",
    "کیک": "cake",
    "گازی": "gazi",
    "گرمی": "garmi",
    "گلستان": "golestan",
    "گیاهی": "giyahi",
    "گیگاهرتز": "gigahertz",
    "یخچال": "yakhchal",
    "یوگا": "yoga",
    "یک": "yek",
    "یکسوساز": "yeksusaz",
}


def _translit_char(char: str) -> str:
    mapping = {
        "ا": "a",
        "آ": "a",
        "ب": "b",
        "پ": "p",
        "ت": "t",
        "ث": "s",
        "ج": "j",
        "چ": "ch",
        "ح": "h",
        "خ": "kh",
        "د": "d",
        "ذ": "z",
        "ر": "r",
        "ز": "z",
        "ژ": "zh",
        "س": "s",
        "ش": "sh",
        "ص": "s",
        "ض": "z",
        "ط": "t",
        "ظ": "z",
        "ع": "a",
        "غ": "gh",
        "ف": "f",
        "ق": "gh",
        "ک": "k",
        "گ": "g",
        "ل": "l",
        "م": "m",
        "ن": "n",
        "و": "v",
        "ه": "h",
        "ی": "i",
        "ء": "",
        "ئ": "i",
        "أ": "a",
        "إ": "e",
        "ؤ": "o",
        "ۀ": "e",
        "ة": "e",
        "\u200c": "",
    }
    return mapping.get(char, "")


_PERSIAN_LETTERS = "\u0621-\u063a\u0641-\u064a\u0671-\u06d3"
_PERSIAN_TOKEN_RE = re.compile(rf"[{_PERSIAN_LETTERS}\u200c]+")


def to_finglish(query: str) -> str:
    """Transliterate Persian words to Latin Finglish, keeping codes and digits."""
    persian_digits = "۰۱۲۳۴۵۶۷۸۹"
    ascii_digits = "0123456789"
    digit_table = str.maketrans(
        {**{p: a for p, a in zip(persian_digits, ascii_digits)}, "؟": "?", "،": ","}
    )
    query = query.translate(digit_table)
    token_re = re.compile(rf"[{_PERSIAN_LETTERS}\u200c]+|[A-Za-z0-9][A-Za-z0-9._+-]*|.")
    pieces: list[str] = []
    for token in token_re.findall(query):
        if _PERSIAN_TOKEN_RE.fullmatch(token):
            if token in FINGLISH:
                pieces.append(FINGLISH[token])
            else:
                pieces.append("".join(_translit_char(ch) for ch in token))
        else:
            pieces.append(token)
    return "".join(pieces)


def to_colloquial(query: str) -> str:
    """Rewrite formal query phrasing into conversational Persian."""
    result = query
    result = re.sub(
        r"^دنبال جایی در (.+) برای (.+) هستم$",
        r"توی \1 یه جایی برای \2 می‌خوام",
        result,
    )
    result = re.sub(
        r"^دنبال (.+) در (.+) هستم$",
        r"توی \2 یه \1 می‌خوام",
        result,
    )
    result = re.sub(
        r"^دنبال (.+) هستم$",
        r"یه \1 می‌خوام",
        result,
    )
    result = re.sub(r"^خرید (.+)$", r"می‌خوام \1 بخرم", result)
    result = re.sub(
        r"^نیاز به (.+) در (.+) دارم$",
        r"توی \2 \1 لازم دارم",
        result,
    )
    result = re.sub(
        r"^کجا می‌توانم (.+) پیدا کنم؟$",
        r"از کجا می‌تونم \1 پیدا کنم؟",
        result,
    )
    result = re.sub(r"^کدام (.+) دارد؟$", r"کدوم \1 داره؟", result)
    result = result.replace(" در ", " توی ")
    result = result.replace("بسته‌بندی", "بسته")
    result = result.replace("می‌دهد", "می‌ده")
    result = result.replace("می‌شود", "می‌شه")
    result = result.replace("دارد", "داره")
    if result == query:
        result = "یه " + query
    return result


def to_typo(query: str) -> str:
    """Introduce one deterministic Persian-script typo into a query."""
    words = list(re.finditer(rf"[{_PERSIAN_LETTERS}]{{4,}}", query))
    if not words:
        words = list(re.finditer(rf"[{_PERSIAN_LETTERS}]+", query))
    if not words:
        return query + "?"
    digest = hashlib.sha256(query.encode("utf-8")).digest()
    pick = digest[0] % len(words)
    match = words[pick]
    word = match.group(0)
    letters = list(word)
    position = 1 + (digest[1] % (len(letters) - 2)) if len(letters) > 2 else 0
    mode = digest[2] % 3
    if mode == 0 and len(letters) > 3:
        del letters[position]
    elif mode == 1 and len(letters) > 3:
        other = min(position + 1, len(letters) - 1)
        letters[position], letters[other] = letters[other], letters[position]
    else:
        substitute = {"ی": "ي", "ک": "ك"}
        replaced = False
        for index, letter in enumerate(letters):
            if letter in substitute:
                letters[index] = substitute[letter]
                replaced = True
                break
        if not replaced:
            letters.insert(position, letters[position])
    typo_word = "".join(letters)
    if typo_word == word:
        typo_word = word + word[-1]
    return query[: match.start()] + typo_word + query[match.end() :]


def to_zwnj(query: str) -> str:
    """Vary half-space usage: space/delete existing ZWNJ or join two words."""
    if "\u200c" in query:
        parts = query.split("\u200c")
        result = parts[0]
        for index, part in enumerate(parts[1:]):
            result += (" " if index % 2 == 0 else "") + part
        return result
    paired = re.search(rf"([{_PERSIAN_LETTERS}]+) ([{_PERSIAN_LETTERS}]+)", query)
    if paired:
        start, end = paired.span()
        return (
            query[:start] + paired.group(1) + "\u200c" + paired.group(2) + query[end:]
        )
    longest = max(
        re.finditer(rf"[{_PERSIAN_LETTERS}]{{2,}}", query),
        key=lambda m: len(m.group(0)),
        default=None,
    )
    if longest:
        word = longest.group(0)
        middle = len(word) // 2
        return (
            query[: longest.start()]
            + word[:middle]
            + "\u200c"
            + word[middle:]
            + query[longest.end() :]
        )
    return query


NEIGHBORHOODS = (
    "مرکز شهر",
    "خیابان امام",
    "شهرک غرب",
    "بلوار گلستان",
    "محله بازار",
    "کوی دانشگاه",
    "شهرک صنعتی",
    "ناحیه شمالی",
)
BRANCHES = ("مرکزی", "شعبه دوم", "شعبه شمال")
STREETS = (
    "خیابان اصلی",
    "بلوار آزادی",
    "خیابان دانشگاه",
    "بلوار شهید بهشتی",
    "خیابان بازار",
    "بلوار گلستان",
    "خیابان کارگر",
    "خیابان فرهنگ",
)
PRICE_RANGES = ("اقتصادی", "متوسط", "لوکس")

CATEGORIES: tuple[dict[str, Any], ...] = (
    {
        "category": "رستوران",
        "names": (
            "باغ بهار",
            "سفره خانه سنتی",
            "دریای شمال",
            "خانه کباب",
            "سبز گیاهی",
        ),
        "services": (
            "غذای سنتی",
            "کباب",
            "غذای دریایی",
            "غذا گیاهی",
            "تحویل بیرون‌بر",
        ),
        "extra": "ساعات کاری ۱۲ تا ۲۳ و امکان رزرو میز.",
    },
    {
        "category": "کافه",
        "names": (
            "قهوه بار",
            "کافه کتاب",
            "صبحانه خانه",
            "کیک و قهوه",
            "کافه دنج",
        ),
        "services": (
            "قهوه تخصصی",
            "صبحانه",
            "کیک خانگی",
            "نوشیدنی سرد",
            "فضای کار",
        ),
        "extra": "مناسب گفت‌وگو و کار با لپ‌تاپ.",
    },
    {
        "category": "نان و شیرینی",
        "names": (
            "نان سنگک",
            "شیرینی سنتی",
            "قنادی گلستان",
            "نان بربری",
            "کیک و دسر",
        ),
        "services": (
            "نان تازه",
            "شیرینی خشک",
            "کیک تولد",
            "شیرینی عید",
            "نان سبوس‌دار",
        ),
        "extra": "پخت روزانه با آرد درجه یک.",
    },
    {
        "category": "داروخانه",
        "names": (
            "داروخانه شبانه‌روزی",
            "داروخانه مرکزی",
            "داروخانه سلامت",
            "داروخانه دکتر",
            "داروخانه شهر",
        ),
        "services": (
            "داروی بدون نسخه",
            "مکمل",
            "لوازم بهداشتی",
            "کنترل فشار خون",
            "پانسمان",
        ),
        "extra": "پذیرش بیمه و مشاوره دارویی.",
    },
    {
        "category": "مطب پزشک",
        "names": (
            "مطب عمومی",
            "کلینیک اطفال",
            "مطب قلب",
            "مطب پوست",
            "مطب داخلی",
        ),
        "services": (
            "ویزیت عمومی",
            "ویزیت اطفال",
            "نوار قلب",
            "مشاوره پوست",
            "چکاپ",
        ),
        "extra": "پذیرش با نوبت تلفنی و اینترنتی.",
    },
    {
        "category": "دندانپزشکی",
        "names": (
            "کلینیک دندانپزشکی",
            "مطب دندانپزشکی",
            "دندانپزشکی لبخند",
            "مرکز ترمیم",
            "دندانپزشکی شبانه‌روزی",
        ),
        "services": (
            "ترمیم دندان",
            "ایمپلنت",
            "ارتودنسی",
            "جرم‌گیری",
            "عصب‌کشی",
        ),
        "extra": "تجهیزات استریل و پذیرش اورژانس.",
    },
    {
        "category": "آرایشگاه",
        "names": (
            "آرایشگاه مردانه",
            "سالن زیبایی",
            "آرایشگاه زنانه",
            "سالن رنگ",
            "آرایشگاه مرکزی",
        ),
        "services": (
            "اصلاح مو",
            "رنگ مو",
            "کراتین",
            "میکاپ",
            "مانیکور",
        ),
        "extra": "نوبت‌دهی حضوری و تلفنی.",
    },
    {
        "category": "تعمیرگاه خودرو",
        "names": (
            "تعمیرگاه مکانیکی",
            "برق خودرو",
            "صافکاری",
            "تعمیرگاه مرکزی",
            "سرویس خودرو",
        ),
        "services": (
            "تعمیر موتور",
            "برق‌رسانی خودرو",
            "صافکاری",
            "روغن‌کشی",
            "عیب‌یابی",
        ),
        "extra": "پذیرش خودروهای ایرانی و خارجی.",
    },
    {
        "category": "تعمیر لوازم خانگی",
        "names": (
            "تعمیر لباسشویی",
            "تعمیر یخچال",
            "تعمیر کولر",
            "تعمیر ماشین ظرفشویی",
            "تعمیرگاه لوازم",
        ),
        "services": (
            "تعمیر لباسشویی",
            "تعمیر یخچال",
            "تعمیر کولر گازی",
            "تعمیر ماشین ظرفشویی",
            "سرویس سالانه",
        ),
        "extra": "اعزام تکنسین به محل و ضمانت تعمیر.",
    },
    {
        "category": "باشگاه ورزشی",
        "names": (
            "باشگاه بدنسازی",
            "استخر",
            "باشگاه یوگا",
            "سالن ورزشی",
            "باشگاه بانوان",
        ),
        "services": (
            "بدنسازی",
            "یوگا",
            "شنا",
            "کلاس هوازی",
            "مربی خصوصی",
        ),
        "extra": "ثبت‌نام ماهانه و سالانه با مشاوره تمرین.",
    },
    {
        "category": "آموزشگاه",
        "names": (
            "آموزشگاه زبان",
            "آموزشگاه کنکور",
            "آموزشگاه موسیقی",
            "آموزشگاه برنامه‌نویسی",
            "آموزشگاه نقاشی",
        ),
        "services": (
            "زبان انگلیسی",
            "آیلتس",
            "کنکور",
            "موسیقی",
            "برنامه‌نویسی",
        ),
        "extra": "کلاس‌های حضوری و آنلاین با مدرس مجرب.",
    },
    {
        "category": "مشاور املاک",
        "names": (
            "مشاور املاک",
            "املاک شهر",
            "مسکن",
            "بنگاه املاک",
            "خانه یار",
        ),
        "services": (
            "خرید خانه",
            "اجاره",
            "رهن",
            "فروش ملک",
            "مشاوره سرمایه‌گذاری",
        ),
        "extra": "بازدید ملک و قرارداد رسمی.",
    },
)


def build_business_listings() -> list[dict[str, Any]]:
    listings: list[dict[str, Any]] = []
    number = 1
    for cat_index, spec in enumerate(CATEGORIES):
        category = spec["category"]
        services = spec["services"]
        for local in range(15):
            base = spec["names"][local % len(spec["names"])]
            branch = BRANCHES[local // len(spec["names"])]
            name = f"{base} {branch}"
            neighborhood = NEIGHBORHOODS[(local + cat_index * 3) % len(NEIGHBORHOODS)]
            listing_services = [
                services[(local * 2) % len(services)],
                services[(local * 2 + 1) % len(services)],
            ]
            street = STREETS[(local + cat_index) % len(STREETS)]
            rating = round(3.4 + ((local * 7 + cat_index * 3) % 16) / 10, 1)
            phone = f"026-555{number:04d}"
            description = (
                f"{category} {name} در {neighborhood}، {street}. "
                f"خدمات: {'، '.join(listing_services)}. {spec['extra']}"
            )
            listings.append(
                {
                    "id": f"biz-{number:03d}",
                    "name": name,
                    "category": category,
                    "neighborhood": neighborhood,
                    "services": listing_services,
                    "description": description,
                    "address": f"{neighborhood}، {street}، پلاک {10 + local}",
                    "phone": phone,
                    "rating": rating,
                    "price_range": PRICE_RANGES[
                        (local + cat_index) % len(PRICE_RANGES)
                    ],
                }
            )
            number += 1
    return listings


def _catalogue_meta(
    rows: list[dict[str, Any]],
) -> list[tuple[dict[str, Any], Any, str]]:
    families_by_noun = sorted(FAMILIES, key=lambda f: len(f.noun), reverse=True)
    meta: list[tuple[dict[str, Any], Any, str]] = []
    for row in rows:
        family = next(
            f for f in families_by_noun if row["name"].startswith(f.noun + " ")
        )
        attrs = sorted(family.attrs, key=len, reverse=True)
        attr = next(a for a in attrs if row["name"].startswith(f"{family.noun} {a} "))
        meta.append((row, family, attr))
    return meta


def build_parts_questions(
    meta: list[tuple[dict[str, Any], Any, str]],
) -> list[dict[str, Any]]:
    rng = random.Random(SEED)

    def gold(predicate) -> list[str]:
        return [
            row["external_id"]
            for row, family, attr in meta
            if predicate(family, attr, row)
        ]

    candidates: list[tuple[str, list[str]]] = []
    for family in FAMILIES:
        for template_index in range(12):
            code = rng.choice(family.codes)
            package = rng.choice(family.packages)
            attr = rng.choice(family.attrs)
            brand = rng.choice(family.brands)
            grade = rng.choice(["اورجینال", "درجه یک", "اقتصادی"])
            if template_index == 0:
                query = f"{family.noun} {attr} بسته‌بندی {package} برند {brand}"
                ids = gold(
                    lambda f, a, r, fam=family, at=attr, pk=package, br=brand: (
                        f is fam and a == at and r["package"] == pk and r["brand"] == br
                    )
                )
            elif template_index == 1:
                query = f"{family.noun} {attr} برند {brand} کیفیت {grade}"
                ids = gold(
                    lambda f, a, r, fam=family, at=attr, br=brand, gr=grade: (
                        f is fam and a == at and r["brand"] == br and r["grade"] == gr
                    )
                )
            elif template_index == 2:
                query = f"{family.noun} {code} در بسته‌بندی {package} کیفیت {grade}"
                ids = gold(
                    lambda f, a, r, fam=family, cd=code, pk=package, gr=grade: (
                        f is fam
                        and r["part_code"] == cd
                        and r["package"] == pk
                        and r["grade"] == gr
                    )
                )
            elif template_index == 3:
                query = f"{family.category} {code} برند {brand} بسته {package}"
                ids = gold(
                    lambda f, a, r, cat=family.category, cd=code, br=brand, pk=package: (
                        f.category == cat
                        and r["part_code"] == cd
                        and r["brand"] == br
                        and r["package"] == pk
                    )
                )
            elif template_index == 4:
                query = f"قطعه {code} {attr} بسته {package} برند {brand}"
                ids = gold(
                    lambda f, a, r, cd=code, at=attr, pk=package, br=brand: (
                        r["part_code"] == cd
                        and a == at
                        and r["package"] == pk
                        and r["brand"] == br
                    )
                )
            elif template_index == 5:
                query = f"خرید {family.noun} {attr} کیفیت {grade} بسته {package}"
                ids = gold(
                    lambda f, a, r, fam=family, at=attr, gr=grade, pk=package: (
                        f is fam and a == at and r["grade"] == gr and r["package"] == pk
                    )
                )
            elif template_index == 6:
                query = f"دنبال {family.noun} با کد {code} و بسته‌بندی {package} برند {brand} هستم"
                ids = gold(
                    lambda f, a, r, cd=code, pk=package, br=brand: (
                        r["part_code"] == cd and r["package"] == pk and r["brand"] == br
                    )
                )
            elif template_index == 7:
                query = f"{family.noun} {code} {attr} برند {brand} کیفیت {grade}"
                ids = gold(
                    lambda f, a, r, cd=code, at=attr, br=brand, gr=grade: (
                        r["part_code"] == cd
                        and a == at
                        and r["brand"] == br
                        and r["grade"] == gr
                    )
                )
            elif template_index == 8:
                query = f"{family.category} {attr} بسته {package} برند {brand} کیفیت {grade}"
                ids = gold(
                    lambda f, a, r, cat=family.category, at=attr, pk=package, br=brand, gr=grade: (
                        f.category == cat
                        and a == at
                        and r["package"] == pk
                        and r["brand"] == br
                        and r["grade"] == gr
                    )
                )
            elif template_index == 9:
                query = f"قطعه {code} برای {family.noun} بسته {package} برند {brand}"
                ids = gold(
                    lambda f, a, r, fam=family, cd=code, pk=package, br=brand: (
                        f is fam
                        and r["part_code"] == cd
                        and r["package"] == pk
                        and r["brand"] == br
                    )
                )
            elif template_index == 10:
                query = f"کد کالای {code} با مشخصه {attr} برند {brand} بسته {package}"
                ids = gold(
                    lambda f, a, r, cd=code, at=attr, br=brand, pk=package: (
                        r["part_code"] == cd
                        and a == at
                        and r["brand"] == br
                        and r["package"] == pk
                    )
                )
            else:
                query = f"{family.noun} {attr} {package} {brand} {grade}"
                ids = gold(
                    lambda f, a, r, fam=family, at=attr, pk=package, br=brand, gr=grade: (
                        f is fam
                        and a == at
                        and r["package"] == pk
                        and r["brand"] == br
                        and r["grade"] == gr
                    )
                )
            if ids:
                candidates.append((query, ids))

    unique: dict[str, list[str]] = {}
    for query, ids in candidates:
        unique.setdefault(query, ids)
    shuffled = list(unique.items())
    rng.shuffle(shuffled)
    selected = shuffled[:QUESTIONS_PER_DOMAIN]
    if len(selected) < QUESTIONS_PER_DOMAIN:
        raise RuntimeError("not enough unique parts questions")
    questions = []
    for index, (query, ids) in enumerate(selected, start=1):
        questions.append(
            {
                "id": f"parts-{index:03d}",
                "domain": "parts",
                "query": query,
                "gold": ids,
            }
        )
    return questions


def build_listing_questions(
    listings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rng = random.Random(SEED + 1)
    templates = (
        ("دنبال {category} در {neighborhood} هستم", "cat_nbhd"),
        ("{category} در {neighborhood} با خدمات {service}", "cat_nbhd_svc"),
        ("{category} با خدمات {service}", "cat_svc"),
        ("بهترین {category} {neighborhood}", "cat_nbhd"),
        (
            "کجا می‌توانم {category} با {service} در {neighborhood} پیدا کنم؟",
            "cat_nbhd_svc",
        ),
        ("{category} خوب در {neighborhood} که {service} ارائه می‌دهد", "cat_nbhd_svc"),
        ("نیاز به {service} در {neighborhood} دارم", "svc_nbhd"),
        ("{service} در {neighborhood}", "svc_nbhd"),
        ("کدام {category} در {neighborhood} {service} دارد؟", "cat_nbhd_svc"),
        ("دنبال جایی در {neighborhood} برای {service} هستم", "svc_nbhd"),
        ("{category} با کیفیت در {neighborhood} برای {service}", "cat_nbhd_svc"),
        ("{service} نزدیک {neighborhood} کجا انجام می‌شود؟", "svc_nbhd"),
    )

    def matches(
        listing: dict[str, Any], kind: str, category: str, nbhd: str, svc: str
    ) -> bool:
        if kind in ("cat_nbhd", "cat_nbhd_svc") and listing["category"] != category:
            return False
        if (
            kind in ("cat_nbhd", "cat_nbhd_svc", "svc_nbhd")
            and listing["neighborhood"] != nbhd
        ):
            return False
        return not (
            kind in ("cat_svc", "cat_nbhd_svc", "svc_nbhd")
            and svc not in listing["services"]
        )

    seen: set[str] = set()
    candidates: list[tuple[str, list[str]]] = []
    for template, kind in templates:
        for listing in listings:
            for service in listing["services"]:
                query = template.format(
                    category=listing["category"],
                    neighborhood=listing["neighborhood"],
                    service=service,
                )
                if query in seen:
                    continue
                seen.add(query)
                ids = [
                    item["id"]
                    for item in listings
                    if matches(
                        item,
                        kind,
                        listing["category"],
                        listing["neighborhood"],
                        service,
                    )
                ]
                candidates.append((query, ids))
    shuffled = list(candidates)
    rng.shuffle(shuffled)
    selected = shuffled[:QUESTIONS_PER_DOMAIN]
    if len(selected) < QUESTIONS_PER_DOMAIN:
        raise RuntimeError("not enough unique listing questions")
    questions = []
    for index, (query, ids) in enumerate(selected, start=1):
        questions.append(
            {
                "id": f"listings-{index:03d}",
                "domain": "business_listings",
                "query": query,
                "gold": ids,
            }
        )
    return questions


def assign_splits(
    parts: list[dict[str, Any]],
    listings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rng = random.Random(SEED + 2)
    questions: list[dict[str, Any]] = []
    for domain_questions in (parts, listings):
        domain_questions = list(domain_questions)
        rng.shuffle(domain_questions)
        half = len(domain_questions) // 2
        for index, question in enumerate(domain_questions):
            question = dict(question)
            question["split"] = "dev" if index < half else "test"
            questions.append(question)
    order = {
        domain: number for number, domain in enumerate(("parts", "business_listings"))
    }
    questions.sort(key=lambda q: (order[q["domain"]], q["split"] != "dev", q["id"]))
    return questions


def build_variants(questions: list[dict[str, Any]]) -> dict[str, Any]:
    transforms = {
        "formal": lambda query: query,
        "colloquial": to_colloquial,
        "finglish": to_finglish,
        "typo": to_typo,
        "zwnj": to_zwnj,
    }
    variants: list[dict[str, Any]] = []
    for question in questions:
        for style in VARIANT_STYLES:
            query = transforms[style](question["query"])
            variants.append(
                {
                    "id": f"{question['id']}-{style}",
                    "base_id": question["id"],
                    "domain": question["domain"],
                    "split": question["split"],
                    "style": style,
                    "query": query,
                    "gold": question["gold"],
                }
            )
    return {
        "version": 1,
        "description": (
            "Surface-form variants of the synthetic retrieval question set: "
            "formal (base query), colloquial, Finglish, one Persian typo and "
            "ZWNJ/spacing variation. Gold results and split match the base."
        ),
        "base_file": "benchmarks/data/retrieval_questions.json",
        "styles": list(VARIANT_STYLES),
        "count": len(variants),
        "variants": variants,
    }


def build_all() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    rows = generate_rows()
    meta = _catalogue_meta(rows)
    listings = build_business_listings()
    parts_questions = build_parts_questions(meta)
    listing_questions = build_listing_questions(listings)
    questions = assign_splits(parts_questions, listing_questions)
    question_set = {
        "version": 1,
        "description": (
            "Synthetic Persian retrieval question set for parts and business "
            "listings. Gold IDs are item external_ids for parts and listing ids "
            "for business listings. All questions are split into dev/test."
        ),
        "domains": {
            "parts": {
                "corpus": "synthetic_catalogue",
                "generator": "behyaab.catalogue.generate_rows",
                "count": len(rows),
                "seed": 1404,
            },
            "business_listings": {
                "corpus_file": "benchmarks/data/business_listings.json",
                "count": len(listings),
            },
        },
        "questions": questions,
    }
    listings_file = {
        "version": 1,
        "description": "Synthetic city business listings for retrieval evaluation.",
        "count": len(listings),
        "listings": listings,
    }
    return question_set, listings_file, build_variants(questions)


def main() -> None:
    question_set, listings_file, variant_set = build_all()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    QUESTIONS_PATH.write_text(
        json.dumps(question_set, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    listings_text = json.dumps(listings_file, ensure_ascii=False, indent=2) + "\n"
    LISTINGS_PATH.write_text(listings_text, encoding="utf-8")
    PACKAGE_LISTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    PACKAGE_LISTINGS_PATH.write_text(listings_text, encoding="utf-8")
    VARIANTS_PATH.write_text(
        json.dumps(variant_set, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "questions": len(question_set["questions"]),
                "listings": len(listings_file["listings"]),
                "variants": len(variant_set["variants"]),
                "outputs": [
                    str(QUESTIONS_PATH),
                    str(LISTINGS_PATH),
                    str(VARIANTS_PATH),
                ],
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
