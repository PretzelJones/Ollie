"""python -m app.seed : add the family's known meals (from Sean's Dinner Menu PDF, 2026-10-22). Safe to run again."""
from __future__ import annotations

from . import core, db
from .config import Settings

MEALS = {
    "home": ["Stuffed Shells", "Baked Ziti", "Chicken Gravy", "Enchiladas", "Baked Potato Soup", "Chicken Parm with Spinach",
             "Chicken Chorizo", "Bangers and Mash", "Pizza", "Roast", "Cheeseburgers and Fries", "Chicken Broccoli",
             "Spaghetti and Meatballs", "Lasagna", "Tacos", "Mommy's Pizza", "Pizza Bubble Bread", "Grilled Chicken"],
    "breakfast_dinner": ["Blueberry Pancakes", "Bacon Pancakes", "Apple Dutch Baby", "French Toast with Apples"],
    "dessert": ["Pumpkin Roll Cake", "Pumpkin Pie"],
    "takeout": ["Marco's", "Papa John's", "Chinese", "Checkers"],
}


def seed(conn) -> int:
    before = len(core.list_family_meals(conn))
    for kind, names in MEALS.items():
        for n in names:
            core.add_family_meal(conn, name=n, kind=kind)
    return len(core.list_family_meals(conn)) - before


if __name__ == "__main__":
    print("added", seed(db.connect(Settings().db_path)), "meals")
