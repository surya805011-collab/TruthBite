from flask import Flask, request, jsonify, render_template
import requests
import os
import sqlite3
import re
from google import genai
from google.genai import types

app = Flask(__name__)

DATABASE_FILE = "products.db"
API_KEY = os.getenv("TRUTHBITE_API_KEY", "dev-key")


# =====================================
# DATABASE
# =====================================

def get_db():
    conn = sqlite3.connect(DATABASE_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    try:
        conn = get_db()
        conn.execute("""
            CREATE TABLE IF NOT EXISTS products (
                barcode TEXT PRIMARY KEY,
                name TEXT,
                brand TEXT,
                ingredients TEXT,
                nutriscore TEXT,
                ecoscore TEXT,
                additives INTEGER,
                allergens TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                points INTEGER DEFAULT 0
            )
        """)
        conn.commit()  # Actually save the tables to disk
        conn.close()
    except Exception as e:
        print(f"[ERROR] Database init failed: {e}")
        raise


init_db()


# =====================================
# AUTH
# =====================================

def check_api_key(req):
    data = req.get_json(silent=True) or {}
    key = req.headers.get("X-API-Key") or data.get("api_key")
    return key == API_KEY


# =====================================
# DB HELPERS
# =====================================

def get_product_from_db(barcode):
    conn = get_db()
    row = conn.execute(
        "SELECT * FROM products WHERE barcode = ?",
        (barcode,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None
    print("LOADED FROM DB:", row)


def save_product(product):
    # BUG FIX 1: Explicit commit so the product is actually written to disk
    conn = get_db()
    conn.execute("""
        INSERT OR REPLACE INTO products VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        product["barcode"],
        product["name"],
        product["brand"],
        product["ingredients"],
        product["nutriscore"],
        product["ecoscore"],
        product["additives"],
        product["allergens"]
    ))
    conn.commit()
    conn.close()


def update_user_points(username, points):
    # BUG FIX 1: Explicit commit
    # BUG FIX 4: Safety check in case SELECT returns nothing
    conn = get_db()
    conn.execute("""
        INSERT INTO users (username, points)
        VALUES (?, ?)
        ON CONFLICT(username) DO UPDATE SET
            points = points + excluded.points
    """, (username, points))
    conn.commit()

    row = conn.execute(
        "SELECT points FROM users WHERE username = ?",
        (username,)
    ).fetchone()
    conn.close()

    if row is None:
        return {"points": points}

    return dict(row)


# =====================================
# LEVEL SYSTEM
# =====================================

LEVELS = [
    (0, "🥚 Beginner"),
    (20, "🌱 Food Explorer"),
    (100, "🔍 Ingredient Detective"),
    (500, "🏆 Health Champion"),
    (1000, "👑 TruthBite Master"),
]


def get_level(points):
    level = LEVELS[0][1]
    for threshold, name in LEVELS:
        if points >= threshold:
            level = name
    return level


# =====================================
# PRODUCT FETCH
# =====================================

def fetch_product(barcode):
   # cached = get_product_from_db(barcode)
   # if cached:
      #  return cached, True

    url = f"https://world.openfoodfacts.org/api/v0/product/{barcode}.json"
    headers = {"User-Agent": "TruthBite/1.0"}

    try:
        res = requests.get(url, headers=headers, timeout=5)
        res.raise_for_status()
    except requests.RequestException:
        return None, False

    data = res.json()
    if data.get("status") != 1:
        return None, False

    p = data["product"]
    nutriments = p.get("nutriments", {})

    product = {
        "barcode": barcode,
        "name": p.get("product_name", "Unknown"),
        "brand": p.get("brands", "Unknown"),
        "ingredients": p.get("ingredients_text_en") or p.get("ingredients_text") or "",
        "nutriscore": p.get("nutriscore_grade", "N"),
        "ecoscore": p.get("ecoscore_grade", "N"),
        "additives": p.get("additives_n", 0),
        "allergens": p.get("allergens", "None"),
        "sugars": nutriments.get("sugars_100g", 0),

"protein": nutriments.get("proteins_100g", 0),

"fiber": nutriments.get("fiber_100g", 0),

"calories": nutriments.get("energy-kcal_100g", 0),

"fat": nutriments.get("fat_100g", 0),
"serving_size": p.get("serving_size", ""),
"quantity": p.get("quantity", ""),
"categories": p.get("categories", ""),
"image_url": p.get("image_url", ""),
"image_front_url": p.get("image_front_url", ""),
    }

   # save_product(product)
    print(product)
    return product, False


# =====================================
# INGREDIENT FLAGS
# =====================================

def parse_flags(product):
    ing = product["ingredients"].lower()

    return {
        "has_sugar": "sugar" in ing and "no sugar" not in ing,
        "has_palm": "palm" in ing,
        "has_hydrogenated": "hydrogenated" in ing,
        "has_whole_wheat": "whole wheat" in ing,
        "has_fiber": "fiber" in ing,
        "has_milk": "milk" in ing,
        "has_protein": "protein" in ing,
        "has_maida": any(x in ing for x in ["maida", "refined wheat flour"]),
    }


# =====================================
# SCORING ENGINE
# =====================================

def calculate_score(product, flags):
    score = 100

    # NutriScore penalty
    nutri_penalty = {
        "b": 5,
        "c": 10,
        "d": 20,
        "e": 30
    }

    score -= nutri_penalty.get(product["nutriscore"].lower(), 0)

    # Additives penalty
    score -= min(product["additives"] * 5, 30)

    # Palm oil
    if flags["has_palm"]:
        score -= 15

    # Hydrogenated fats
    if flags["has_hydrogenated"]:
        score -= 15

    # Ingredients
    ingredients = product.get("ingredients", "").lower()

    # Energy drinks
    if "energy drink" in product.get("categories", "").lower():
        score -= 15

    # Caffeine
    if "caffeine" in ingredients:
        score -= 5

    # Nutrition data
    nutrition = product.get("nutriments", {})
    sugar = product.get("sugars", 0)

    # Quantity calculation
    quantity = product.get("quantity", "")
    quantity_ml = 100

    if "ml" in quantity.lower():
        try:
            quantity_ml = int(
                quantity.lower().replace("ml", "").strip()
            )
        except:
            quantity_ml = 100

    total_sugar = sugar * quantity_ml / 100

    print("Sugar per 100ml:", sugar)
    print("Quantity:", quantity)
    print("Quantity ml:", quantity_ml)
    print("Total sugar:", total_sugar)



    # Juice-specific sugar penalty
    if "juice" in product.get("categories", "").lower():
        if sugar > 10:
            score -= 15
        elif sugar > 5:
            score -= 8

    # General sugar penalty
    score -= min(15, total_sugar * 0.5)

    # Whole wheat bonus
    if flags["has_whole_wheat"]:
        score += 10

    # Fiber bonus
    if flags["has_fiber"]:
        score += 5

    # Protein bonus
    protein = product.get("protein", 0)

    if protein >= 25:
        score += 15
    elif protein >= 15:
        score += 10
    elif protein >= 8:
        score += 5

    return max(0, min(100, score))


def get_grade(score):
    if score >= 90:
        return "A 🌟 Excellent"
    elif score >= 75:
        return "B 🟢 Good"
    elif score >= 60:
        return "C 🟡 Moderate"
    elif score >= 40:
        return "D 🟠 Caution"
    return "E 🔴 Poor"

def generate_verdict(product, score, flags):

    verdict = []

    if product.get("sugars", 0) > 15:
        verdict.append("High sugar content lowers the nutritional quality.")

    elif product.get("sugars", 0) > 5:
        verdict.append("Contains a moderate amount of sugar.")

    if product.get("additives", 0) >= 5:
        verdict.append("Contains several additives and is heavily processed.")

    elif product.get("additives", 0) >= 2:
        verdict.append("Contains some additives.")

    if flags.get("has_fiber"):
        verdict.append("Provides dietary fiber which is beneficial.")

    if flags.get("has_whole_wheat"):
        verdict.append("Whole grains improve overall nutrition.")

    if score >= 80:
        verdict.append("Suitable for regular consumption.")
    elif score >= 60:
        verdict.append("Generally a good choice in moderation.")
    elif score >= 40:
        verdict.append("Best consumed occasionally.")
    else:
        verdict.append("Not recommended for frequent consumption.")

    return " ".join(verdict)


# =====================================
# AI TRUTH CHECKER 🔥
# =====================================

def ai_truth_checker(product, flags):
    ing = product["ingredients"].lower()

    claims = []
    evidence = []

    if "no sugar" in ing or "sugar free" in ing:
        claims.append("No Sugar Claim")
    if flags["has_whole_wheat"]:
        claims.append("Whole Wheat / Healthy Grain Claim")
    if flags["has_protein"]:
        claims.append("High Protein Claim")
    if "natural" in ing:
        claims.append("Natural / Clean Label Claim")

    if flags["has_sugar"]:
        evidence.append("Contains sugar / sweeteners")
    if flags["has_maida"]:
        evidence.append("Contains refined flour (maida)")
    if flags["has_palm"]:
        evidence.append("Contains palm oil")
    if flags["has_hydrogenated"]:
        evidence.append("Contains hydrogenated oils")

    score = 0
    if "No Sugar Claim" in claims and flags["has_sugar"]:
        score -= 2
    if "Whole Wheat / Healthy Grain Claim" in claims and flags["has_maida"]:
        score -= 1
    if "Natural / Clean Label Claim" in claims and flags["has_hydrogenated"]:
        score -= 2

    if len(evidence) == 0:
        verdict = "✅ Truthful"
    elif score <= -2:
        verdict = "❌ Misleading"
    else:
        verdict = "⚠ Partially True"

    return {
        "claims_detected": claims,
        "ingredient_evidence": evidence,
        "verdict": verdict
    }


# =====================================
# POINTS SYSTEM
# =====================================

def points_for_scan(score, cached):
    base = 1
    grade = get_grade(score)[0]

    bonus = {"A": 3, "B": 2, "C": 1, "D": 0, "E": 0}.get(grade, 0)
    new_bonus = 0 if cached else 2

    return base + bonus + new_bonus


# =====================================
# MAIN ROUTE
# =====================================

@app.route("/scan", methods=["POST"])
def scan():

    if False:
        return jsonify({"error": "Unauthorized"}), 401

    data = request.get_json(silent=True) or {}

    barcode = str(data.get("barcode", ""))

    if not re.fullmatch(r"\d{8,14}", barcode):
        return jsonify({"error": "Invalid barcode"}), 400

    username = str(data.get("username", "Guest")).strip()

    if not re.fullmatch(r"[\w\.-]{1,32}", username):
        username = "Guest"

    profile = data.get("profile", "general")

    product, cached = fetch_product(barcode)

    if not product:
        return jsonify({"error": "Not found"}), 404

    flags = parse_flags(product)
    score = calculate_score(product, flags)
    pts = points_for_scan(score, cached)
    user = update_user_points(username, pts)

   

    # BUG FIX 2: Filter out None values — before this, you'd get [None, None] in JSON
    good = [
        "🌾 Whole Wheat" if flags["has_whole_wheat"] else None,
        "🍎 Fiber" if flags["has_fiber"] else None,
        "🧪 No additives" if product["additives"] == 0 else None,
       f"💪 {round(product['protein'], 1)}g protein"
if product.get("protein", 0) >= 5
else None,

f"🌾 {product['fiber']}g fiber"
if product.get("fiber", 0) >= 3
else None,
    ]
    bad = [
       f"🔍 {round(product.get('sugars', 0), 1)}g sugar" if product.get('sugars', 0) > 0 else None,
        "🌴 Palm oil" if flags["has_palm"] else None,
        f"🧪 {product['additives']} additives" if product["additives"] > 2 else None,

    ]
    print(product)
    print("Image URL:", product.get("image_url"))
    print("Front Image URL:", product.get("image_front_url"))

    return jsonify({
        "product": product,
        "truthbite_score": score,
        "good_points": good,
"bad_points": bad,
"image_url": product.get("image_front_url", ""),
        "truthbite_grade": get_grade(score),
        "ai_truth_checker": ai_truth_checker(product, flags),
        "good_points": [x for x in good if x is not None],
        "bad_points": [x for x in bad if x is not None],
        "verdict": generate_verdict(product, score, flags),
        "marketing_vs_reality": ["⚠ Check ingredients vs claims"],
        "user": {
            "username": username,
            "points": user["points"],
            "level": get_level(user["points"])
        },
        "points_earned": pts,
        "cached": cached
    })


# =====================================
# HOME
# =====================================

@app.route("/")
def home():
    return jsonify({"message": "TruthBite API 🚀 running"})

@app.route("/ui")
def ui():
    return render_template("index.html")
import os


@app.route("/calorie-check", methods=["POST"])
def calorie_check():
    try:
        image = request.files.get("image")

        if not image:
            return jsonify({"error": "Please upload a food image."}), 400

        client = genai.Client(
            api_key=os.environ.get("GEMINI_API_KEY")
        )

        response = client.models.generate_content(
            model="gemini-2.5-flash",
            contents=[
                "Identify the food in this image. Estimate calories "
                "for the visible serving. Also estimate protein, "
                "carbohydrates and fat in grams. Clearly mention "
                "that all values are approximate.",
                types.Part.from_bytes(
                    data=image.read(),
                    mime_type=image.mimetype
                )
            ]
        )

        return jsonify({"result": response.text})

    except Exception as e:
        return jsonify({"error": str(e)}), 500

if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", 5000))
    )
    