"""The page speaks to a woman; for a man the same phrases are swapped when the page is sent to him.

Only the app's own phrases, long enough not to match anything else. Product names come later, with the
data, so they are never touched. `missing(html)` lists phrases that no longer appear in the page:
run `python -m grocery_checker.wording` after changing texts.
"""
from __future__ import annotations

import re

MALE = {
    "חשבי את הסל הזול ביותר": "חשב את הסל הזול ביותר",
    "`חשבי סל$": "`חשב סל$",
    "בני רשימה ולחצי על": "בנה רשימה ולחץ על",
    "הקלידי מוצר, מותג או ברקוד": "הקלד מוצר, מותג או ברקוד",
    "כווני את הברקוד": "כוון את הברקוד",
    "לחצי להגדלה": "לחץ להגדלה",
    "לחצי לביטול": "לחץ לביטול",
    "לחצי על ״תחליפים״": "לחץ על ״תחליפים״",
    "לחצי על ״": "לחץ על ״",
    "חשבי שוב כדי": "חשב שוב כדי",
    "יוצאת לסופר": "יוצא לסופר",
    "<b>את ב${": "<b>אתה ב${",
    "באיזה סניף את?": "באיזה סניף אתה?",
    "חוסכת ${": "חוסך ${",
    "היית משלמת": "היית משלם",
    "בחרי עיר": "בחר עיר",
    "בחרי רשת": "בחר רשת",
    "בחרי לפחות": "בחר לפחות",
    "בחרי את האייפון": "בחר את האייפון",
    "נסי לצלם": "נסה לצלם",
    "נסי מילים": "נסה מילים",
    "הוסיפי מהמאגר": "הוסף מהמאגר",
    "או חפשי למעלה": "או חפש למעלה",
    "סמני את כל": "סמן את כל",
    "סמני כל מוצר": "סמן כל מוצר",
    "כשתסיימי": "כשתסיים",
    "שלחי אותו לאייפון": "שלח אותו לאייפון",
    "ופתחי ב-Safari": "ופתח ב-Safari",
}


def for_man(html: str) -> str:
    return re.sub("|".join(map(re.escape, sorted(MALE, key=len, reverse=True))), lambda m: MALE[m.group()], html)


def missing(html: str) -> list[str]:
    return [p for p in MALE if p not in html]


if __name__ == "__main__":
    from pathlib import Path
    page = (Path(__file__).parent / "static" / "index.html").read_text(encoding="utf-8")
    print("לא נמצאו בדף:", missing(page) or "אין, הכול תקין")
