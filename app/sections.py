"""Store sections for the shopping list, guessed from the item name with a plain word list (no AI needed).
Order follows a typical walk through a grocery store."""
from __future__ import annotations

import re

SECTIONS = ("produce", "bakery", "meat", "dairy", "frozen", "pantry", "snacks", "drinks", "baby", "household",
            "personal", "other")

LABELS = {"produce": "Produce", "bakery": "Bakery & bread", "meat": "Meat & seafood", "dairy": "Dairy & eggs",
          "frozen": "Frozen", "pantry": "Pantry & canned", "snacks": "Snacks & cereal", "drinks": "Drinks",
          "baby": "Baby", "household": "Household", "personal": "Health & personal", "other": "Other"}

# Where a bought item usually goes in the house.
HOME = {"produce": "fridge", "meat": "fridge", "dairy": "fridge", "frozen": "freezer", "bakery": "counter"}

# Phrases are checked first, so "ice cream" beats "cream" and "fruit snacks" beats "fruit".
_PHRASES = {
    "ice cream": "frozen", "freeze dried": "snacks", "mac cheese": "pantry", "mac and cheese": "pantry",
    "candy corn": "snacks", "diced tomatoes": "pantry", "crushed tomatoes": "pantry", "peeled tomatoes": "pantry",
    "stewed tomatoes": "pantry", "tomato paste": "pantry", "tomato sauce": "pantry", "san marzano": "pantry",
    "cheese balls": "snacks", "cheese pizza": "frozen", "evaporated milk": "pantry", "condensed milk": "pantry",
    "almond milk": "dairy", "oat milk": "dairy", "beef jerky": "snacks", "tater tots": "frozen", "pizza rolls": "frozen", "frozen pizza": "frozen",
    "sour cream": "dairy", "half and half": "dairy", "cottage cheese": "dairy", "cream cheese": "dairy",
    "hot dogs": "meat", "lunch meat": "meat", "ground beef": "meat", "ground turkey": "meat",
    "english muffins": "bakery", "hamburger buns": "bakery",
    "peanut butter": "pantry", "baking powder": "pantry", "baking soda": "pantry", "salad dressing": "pantry",
    "fruit snacks": "snacks", "granola bars": "snacks",
    "juice boxes": "drinks", "capri sun": "drinks",
    "pull ups": "baby", "baby food": "baby",
    "paper towels": "household", "toilet paper": "household", "dish soap": "household", "trash bags": "household",
    "plastic wrap": "household", "aluminum foil": "household", "light bulbs": "household", "dryer sheets": "household",
    "dishwasher pods": "household", "ziploc bags": "household",
    "dr pepper": "drinks", "canada dry": "drinks", "root beer": "drinks", "ginger ale": "drinks",
    "mountain dew": "drinks", "diet coke": "drinks", "coca cola": "drinks", "zero sugar": "drinks",
    "body wash": "personal", "band aids": "personal",
}

_WORDS = {
    "frozen": "frozen popsicles waffles nuggets pizza",
    "produce": "apple apples banana bananas grapes strawberries blueberries berries lettuce salad spinach tomato "
               "tomatoes onion onions potato potatoes carrot carrots celery cucumber cucumbers peppers broccoli avocado "
               "avocados lemon lemons lime limes garlic cilantro parsley fruit vegetables veggies corn mushrooms zucchini "
               "squash orange oranges pear pears peach peaches melon watermelon cantaloupe kale herbs ginger",
    "bakery": "bread buns rolls bagel bagels muffins tortillas tortilla croissants cake donuts pita",
    "meat": "chicken beef steak steaks pork bacon sausage ham turkey meat salmon shrimp fish tuna deli pepperoni "
            "meatballs ribs",
    "dairy": "milk eggs egg cheese butter yogurt cream creamer mozzarella cheddar parmesan margarine",
    "pantry": "mac pasta rice beans sauce soup flour sugar oil vinegar spices salt seasoning broth stock noodles spaghetti "
              "shells ziti penne macaroni ketchup mustard mayo mayonnaise jelly jam honey syrup yeast oats oatmeal "
              "salsa dressing",
    "snacks": "chips crackers cookies cereal snacks popcorn pretzels goldfish candy chocolate nuts",
    "drinks": "juice soda water coffee tea gatorade lemonade seltzer beer wine cola coke pepsi sprite",
    "baby": "diapers wipes formula",
    "household": "tissues napkins detergent sponges cleaner bleach batteries foil",
    "personal": "shampoo conditioner toothpaste toothbrush deodorant soap lotion medicine tylenol advil motrin "
                "vitamins bandaids razors floss sunscreen",
}
_SINGLE = {w: sec for sec, words in _WORDS.items() for w in words.split()}


def guess(name: str) -> str:
    text = " " + " ".join(re.sub(r"[^a-z ]+", " ", name.lower().replace("&", " ")).split()) + " "
    if " frozen " in text:
        return "frozen"
    for phrase, sec in _PHRASES.items():
        if f" {phrase} " in text:
            return sec
    # The last known word usually names the thing ("strawberry yogurt" is yogurt, "chocolate milk" is milk).
    for w in reversed(text.split()):
        if w in _SINGLE:
            sec = _SINGLE[w]
            if sec == "produce" and any(f" {c} " in text for c in ("can", "cans", "canned")):
                return "pantry"                     # canned tomatoes and corn live in the pantry aisle
            return sec
    return "other"


# Drinks aren't tracked in the pantry (they're never part of a meal, so nobody would take them out again); the
# weekly regulars cover buying them. Milk stays: it's a cooking ingredient.
_DRINK_PHRASES = ("creamer", "coffee mate", "coffeemate", "oat milk", "oatmilk", "almond milk", "almondmilk", "soy milk",
                  "sparkling cider", "sparkling juice", "energy drink", "sports drink", "iced tea", "cold brew")
_NOT_DRINKS = ("lemon juice", "lime juice", "clam juice", "pickle juice", "cooking wine", "vinegar", "broth", "stock",
               "evaporated", "condensed", "malted milk", "syrup", "sauce", "soup", "mix", "jell", "jam")


def is_drink(name: str) -> bool:
    text = " " + " ".join(re.sub(r"[^a-z ]+", " ", name.lower().replace("&", " ")).split()) + " "
    if any(f" {w}" in text for w in _NOT_DRINKS):
        return False
    text = re.sub(r" (packed )?in (water|oil|juice|syrup|light syrup|heavy syrup) ", " ", text)     # tuna in water, peaches in juice
    return guess(text) == "drinks" or any(f" {p}" in text for p in _DRINK_PHRASES)
