"""Taxonomy & structural templates seeder (Section 8).

Zero fabricated products, zero invented brands, zero fabricated prices, and zero dummy stock balances.
Seeds ONLY the 12 standardized textile category families, subcategories, and 9 normalized variant attribute axes.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass


@dataclass(frozen=True)
class FamilyDefinition:
    name: str
    urdu_name: str
    default_item_type: str  # STANDARD | ROLL_FABRIC | VIRTUAL_BUNDLE | PREASSEMBLED_BUNDLE | SERVICE
    default_unit_code: str
    track_stock: int
    subcategories: tuple[tuple[str, str], ...]


PRODUCT_FAMILIES: tuple[FamilyDefinition, ...] = (
    FamilyDefinition(
        name="Bedsheet Sets",
        urdu_name="بیڈ شیٹ سیٹ",
        default_item_type="STANDARD",
        default_unit_code="SET",
        track_stock=1,
        subcategories=(
            ("Cotton Printed", "کاٹن پرنٹڈ"),
            ("Cotton Solid", "کاٹن سادہ"),
            ("Sateen", "ساٹن"),
            ("Percale", "پرکیل"),
            ("Microfiber", "مائیکرو فائبر"),
            ("Jacquard", "جیکارڈ"),
            ("Bridal / Velvet", "برائیڈل / ویلوٹ"),
            ("Embroidered", "کڑھائی والی"),
            ("Elastic Fitted", "فٹڈ ایلاسٹک"),
            ("Single Bed", "سنگل بیڈ"),
            ("Twin Pack", "ٹوین پیک"),
            ("King Size", "کنگ سائز"),
            ("Super King", "سپر کنگ"),
            ("Kids Printed", "بچوں کی پرنٹڈ"),
        ),
    ),
    FamilyDefinition(
        name="Duvet & Quilt Covers",
        urdu_name="ڈیووے اور لحاف کور",
        default_item_type="STANDARD",
        default_unit_code="SET",
        track_stock=1,
        subcategories=(
            ("Single", "سنگل"),
            ("Double / Queen", "ڈبل / کوئین"),
            ("King", "کنگ"),
            ("Bridal", "برائیڈل"),
        ),
    ),
    FamilyDefinition(
        name="Comforters & Quilts (Razai)",
        urdu_name="کمفرٹر اور رضائی",
        default_item_type="STANDARD",
        default_unit_code="PCS",
        track_stock=1,
        subcategories=(
            ("Microfiber Comforter", "مائیکرو فائبر کمفرٹر"),
            ("Cotton Razai", "کاٹن رضائی"),
            ("Winter Heavyweight", "سردیوں کی ہیوی رضائی"),
        ),
    ),
    FamilyDefinition(
        name="Blankets & Throws",
        urdu_name="کمبل اور تھرو",
        default_item_type="STANDARD",
        default_unit_code="PCS",
        track_stock=1,
        subcategories=(
            ("Mink / Acrylic Blanket", "منک کمبل"),
            ("Flannel Fleece", "فلیس کمبل"),
            ("Sofa Throw", "صوفہ تھرو"),
        ),
    ),
    FamilyDefinition(
        name="Pillow & Cushion Covers",
        urdu_name="تکیہ اور کشن کور",
        default_item_type="STANDARD",
        default_unit_code="PAIR",
        track_stock=1,
        subcategories=(
            ("Standard Pillow Pair", "معیاری تکیہ جوڑا"),
            ("Bolster / Gao Takia", "گاؤ تکیہ"),
            ("Embroidered Cushion", "کڑھائی کشن"),
        ),
    ),
    FamilyDefinition(
        name="Mattress Protectors & Toppers",
        urdu_name="میٹرس پروٹیکٹر اور ٹاپر",
        default_item_type="STANDARD",
        default_unit_code="PCS",
        track_stock=1,
        subcategories=(
            ("Waterproof Terry", "واٹر پروف ٹیری"),
            ("Quilted Topper", "کولٹڈ ٹاپر"),
            ("Zippered Encasement", "زپ والا کور"),
        ),
    ),
    FamilyDefinition(
        name="Bath Linen & Towels",
        urdu_name="تولیے اور باتھ لینن",
        default_item_type="STANDARD",
        default_unit_code="PCS",
        track_stock=1,
        subcategories=(
            ("Bath Towel", "باتھ تولیہ"),
            ("Hand Towel", "ہینڈ تولیہ"),
            ("Bath Sheet", "باتھ شیٹ"),
            ("Bathrobe", "باتھ روب"),
        ),
    ),
    FamilyDefinition(
        name="Cushion & Pillow Inserts",
        urdu_name="کشن اور تکیہ فلنگ",
        default_item_type="STANDARD",
        default_unit_code="PCS",
        track_stock=1,
        subcategories=(
            ("Hollow Fiber", "ہالو فائبر"),
            ("Ball Fiber", "بال فائبر"),
            ("Memory Foam", "میموری فوم"),
        ),
    ),
    FamilyDefinition(
        name="Unstitched / Thaan Fabric",
        urdu_name="ان سٹچڈ / تھان کپڑا",
        default_item_type="ROLL_FABRIC",
        default_unit_code="MTR",
        track_stock=1,
        subcategories=(
            ("Cotton Poplin", "کاٹن پاپلن"),
            ("T/C Blending", "ٹی سی بلینڈ"),
            ("Sateen Stripe", "ساٹن پٹی"),
            ("Sheeting", "شیٹنگ کپڑا"),
        ),
    ),
    FamilyDefinition(
        name="Curtains & Home Drapes",
        urdu_name="پردے",
        default_item_type="STANDARD",
        default_unit_code="PCS",
        track_stock=1,
        subcategories=(
            ("Eyelet Panel", "آئی لیٹ پردہ"),
            ("Blackout", "بلیک آؤٹ پردہ"),
            ("Sheer / Net", "نیٹ پردہ"),
        ),
    ),
    FamilyDefinition(
        name="Rugs, Runners & Prayer Mats",
        urdu_name="قالین، رنر اور جائے نماز",
        default_item_type="STANDARD",
        default_unit_code="PCS",
        track_stock=1,
        subcategories=(
            ("Bedside Runner", "بیڈ سائیڈ رنر"),
            ("Janamaz", "جائے نماز"),
        ),
    ),
    FamilyDefinition(
        name="Custom Tailoring Services",
        urdu_name="سلائی کی خدمات",
        default_item_type="SERVICE",
        default_unit_code="SRV",
        track_stock=0,
        subcategories=(
            ("Stitching Service", "سلائی"),
            ("Alteration", "الٹریشن"),
            ("Piping / Frill Add-On", "پائپنگ / فرل"),
        ),
    ),
)

ATTRIBUTE_AXES: tuple[tuple[str, str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "SIZE",
        "Size",
        "TEXT",
        (
            ("Single", "سنگل"),
            ("Double", "ڈبل"),
            ("Queen", "کوئین"),
            ("King", "کنگ"),
            ("Super King", "سپر کنگ"),
            ("Standard", "معیاری"),
        ),
    ),
    (
        "COLOR",
        "Color / Shade",
        "TEXT",
        (
            ("White", "سفید"),
            ("Ivory", "آئیوری"),
            ("Beige", "بیج"),
            ("Grey", "سرمئی"),
            ("Navy", "نیوی"),
            ("Maroon", "میرون"),
            ("Emerald", "سبز"),
            ("Black", "کالا"),
            ("Multi", "ملٹی کلر"),
        ),
    ),
    (
        "DESIGN",
        "Design / Pattern",
        "TEXT",
        (
            ("Floral", "پھول دار"),
            ("Geometric", "جیومیٹرک"),
            ("Solid", "سادہ"),
            ("Striped", "دھاری دار"),
            ("Damask", "ڈیمیسک"),
            ("Embroidered", "کڑھائی"),
            ("Bridal", "برائیڈل"),
        ),
    ),
    (
        "FABRIC",
        "Fabric Quality",
        "TEXT",
        (
            ("100% Cotton", "100% کاٹن"),
            ("Cotton Sateen", "کاٹن ساٹن"),
            ("Percale", "پرکیل"),
            ("Polycotton (PC)", "پولی کاٹن"),
            ("Microfiber", "مائیکرو فائبر"),
            ("Velvet", "ویلوٹ"),
            ("Jacquard", "جیکارڈ"),
        ),
    ),
    (
        "THREAD_COUNT",
        "Thread Count",
        "TEXT",
        (
            ("144 TC", ""),
            ("200 TC", ""),
            ("250 TC", ""),
            ("300 TC", ""),
            ("400 TC", ""),
            ("600 TC", ""),
        ),
    ),
    (
        "PIECE_COUNT",
        "Piece Count",
        "TEXT",
        (
            ("1 Pc", "1 پیس"),
            ("2 Pc", "2 پیس"),
            ("3 Pc", "3 پیس"),
            ("4 Pc", "4 پیس"),
            ("5 Pc", "5 پیس"),
            ("6 Pc", "6 پیس"),
            ("7 Pc", "7 پیس"),
            ("10 Pc", "10 پیس"),
        ),
    ),
    (
        "FINISH",
        "Finish",
        "TEXT",
        (
            ("Printed", "پرنٹڈ"),
            ("Dyed", "ڈائیڈ"),
            ("Mercerized", "مرسرائیزڈ"),
            ("Fitted Elastic", "فٹڈ ایلاسٹک"),
            ("Frilled", "فرل"),
        ),
    ),
    (
        "GRADE",
        "Mill Grade",
        "TEXT",
        (
            ("A-Grade", "اے گریڈ"),
            ("Export Leftover", "ایکسپورٹ لیفٹ اوور"),
            ("Fresh Mill", "فریش مل"),
        ),
    ),
    (
        "PACKAGING",
        "Packaging",
        "TEXT",
        (
            ("PVC Zip Bag", "پی وی سی بیگ"),
            ("Box Pack", "باکس پیک"),
            ("Bridal Suitcase", "برائیڈل سوٹ کیس"),
            ("Loose", "کھلا"),
        ),
    ),
)

FAMILY_TEMPLATE_MAP: dict[str, FamilyDefinition] = {f.name: f for f in PRODUCT_FAMILIES}


def ensure_catalogue_taxonomy_seeded(conn: sqlite3.Connection) -> dict[str, int]:
    """Idempotently seed the 12 textile families, subcategories, and 9 attribute axes.

    Strictly inserts NO products, NO brands, NO prices, and NO stock balances.
    """
    categories_inserted = 0
    attributes_inserted = 0
    values_inserted = 0

    for fam in PRODUCT_FAMILIES:
        parent_row = conn.execute(
            "SELECT id FROM categories WHERE parent_id IS NULL AND name = ?;",
            (fam.name,),
        ).fetchone()
        if parent_row is None:
            cur = conn.execute(
                "INSERT INTO categories (parent_id, name, urdu_name, level, is_active) VALUES (NULL, ?, ?, 1, 1);",
                (fam.name, fam.urdu_name),
            )
            parent_id = int(cur.lastrowid)
            categories_inserted += 1
        else:
            parent_id = int(parent_row[0])

        for sub_en, sub_ur in fam.subcategories:
            sub_row = conn.execute(
                "SELECT id FROM categories WHERE parent_id = ? AND name = ?;",
                (parent_id, sub_en),
            ).fetchone()
            if sub_row is None:
                conn.execute(
                    "INSERT INTO categories (parent_id, name, urdu_name, level, is_active) VALUES (?, ?, ?, 2, 1);",
                    (parent_id, sub_en, sub_ur),
                )
                categories_inserted += 1

    for code, name, data_type, values in ATTRIBUTE_AXES:
        attr_row = conn.execute(
            "SELECT id FROM attributes WHERE code = ?;",
            (code,),
        ).fetchone()
        if attr_row is None:
            cur = conn.execute(
                "INSERT INTO attributes (code, name, data_type) VALUES (?, ?, ?);",
                (code, name, data_type),
            )
            attr_id = int(cur.lastrowid)
            attributes_inserted += 1
        else:
            attr_id = int(attr_row[0])

        for val, ur_val in values:
            val_row = conn.execute(
                "SELECT id FROM attribute_values WHERE attribute_id = ? AND value = ?;",
                (attr_id, val),
            ).fetchone()
            if val_row is None:
                conn.execute(
                    "INSERT INTO attribute_values (attribute_id, value, urdu_value) VALUES (?, ?, ?);",
                    (attr_id, val, ur_val),
                )
                values_inserted += 1

    return {
        "categories_inserted": categories_inserted,
        "attributes_inserted": attributes_inserted,
        "values_inserted": values_inserted,
    }
