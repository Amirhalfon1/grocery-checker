""""להיכנס לסופר": everything one branch sells, by category and kind, with free text search inside it."""
from __future__ import annotations

import re
import threading
from datetime import datetime

from grocery_checker import categories, geo, products, promos, service
from grocery_checker.chains import CHAINS
from grocery_checker.text import normalize, stem, tokens

# Shelves inside a category: (name, first words of a product). "~" = any ending. A product whose FIRST word is
# here belongs to that category, whatever else its name says ("פסטה ברוטב..." is pasta); the others get their
# category from the keyword rules and their shelf from any word in the name.
_SHELVES = {
    "produce": [("ירקות", "תפוח_אדמה תפוחי_אדמה אספרגוס אנדיב גמבה במיה פקוס עגבני~ מלפפון מלפפונים בצל גזר חסה כרוב~ קישוא~ חציל~ סלק ברוקולי כרובית סלרי צנון צנונית דלעת בטטה תפוא תפוד תפוחי_אדמה שום פלפל קולורבי שומר ארטישוק לוף כרישה"),
                ("פירות", "תפוח תפוחי תפוז תפוזים בננה בננות לימון אגס~ ענבים אבטיח מלון שזיף~ קלמנטינ~ תות קיווי מנגו רימון~ פפאיה אשכולי~ אננס אפרסק~ נקטרינ~ אבוקדו פומלה פומלית אפרסמון"),
                ("עשבי תיבול", "פטרוזיליה כוסברה שמיר נענע בזיל עירית רוקט רוקולה תרד לואיזה בזיליקום"), ("פטריות", "פטרי~ פיטרי~"), ("תמרים", "תמר תמרים מגהול")],
    "bread": [("לחם", "לחם"), ("לחמניות ובגטים", "לחמני~ באגט~ בגט~ גבט~ ציאבט~"), ("פיתות וטורטיות", "פית~ לאפ~ טורטי~"), ("חלות", "חלה חלות חלת"),
              ("מאפים", "קרואסון~ מאפה מאפי כעך כעכי ~בייגל"), ("קרקרים וצנימים", "צנימ~ טוסטע~ פתית_קלוי")],
    "dairy": [("חלב", "חלב"), ("ביצים", "ביצים ביצי"), ("גבינות", "גבינ~ קוטג~ מוצרלה בולגרית צפתית פטה פרמזן גאודה קממבר ברי ריקוטה מסקרפונה עמק נעם לאבנה לבנה טל"),
              ("יוגורטים ומעדנים", "יוגורט~ מעדן מעדני מילקי משקה_חלב מולר אקטימל דנונה דני יופלה גמדים אקטיביה פרו שוקו"), ("חמאה ושמנת", "חמאה חמאת שמנת מרגרינ~ קצפת"),
              ("תחליפי חלב וטופו", "טופו אלפרו משקה_שקדים משקה_סויה משקה_שיבולת משקה_אורז משקה_קוקוס")],
    "meat": [("עוף והודו", "עוף חזה פרגי~ כרעי~ כנפיים שוקי~ הודו שניצל~ שניצלונ~"), ("בקר וטלה", "בקר סטייק~ אנטריקוט אסאדו צלי בשר טלה כבש סינטה שייטל כתף אונטריב"),
             ("דגים", "דג דגי סלמון אמנון דניס לברק מושט נסיכת בורי הרינג פורל טונה_טרי~"), ("נקניקים", "נקניק~ פסטרמ~ סלמי קבנוס"), ("המבורגר וקבב", "המבורגר~ קבב~ קציצ~ טחון שישליק")],
    "frozen": [("גלידות", "גליד~ ארטיק~ קרטיב~ מגנום שלגון שלגונ~ קורנטו"), ("בצקים ומאפים", "בצק בורקס~ גחנון מלוואח מלאווח ג'חנון פילו עלי_פילו"), ("פיצות", "פיצה פיצות"),
               ("ירקות קפואים", "אפונ~ שעועית ברוקולי תירס לקט תערובת_ירקות"), ("צמחוני וטבעול", "טבעול צמחוני~ ויוה"), ("קובה וכיסונים", "קובה קובות כיסונ~ קרפל~ גיוזה")],
    "dry": [("אורז", "אורז"), ("פסטה ואטריות", "פסטה פסטות ספגטי פנה ברילה אטריות איטריות נודלס ניוקי לזניה פתיתים פתיתי פוזילי מקרוני"),
            ("קינואה, בורגול וקוסקוס", "קינואה בורגול קוסקוס כוסמת גריסים גריסי פריקי חיטה"), ("קטניות", "עדשים עדשי שעועית חומוס_יבש גרגירי גרגרי אפונה_יבשה פול קטניות לוביה"),
            ("קמח ואפייה", "קמח שמרים אבקת_אפייה אבקת_אפיה סולת קורנפלור פירורי פירורית פנקו פודינג וניל תמצית סוכר_וניל תערובת_לעוג~ תערובת_לעוגת קוקוס"),
            ("סוכר ומלח", "סוכר מלח ממתיק סטיביה סוכרלוז"), ("שמן", "שמן תרסיס_שמן"), ("מרקים ומנות מהירות", "מרק מנה פירה"), ("זרעים", "שומשום פשתן צ'יה זרעי פרג")],
    "canned": [("טונה ודגים", "טונה סרדינ~"), ("רטבים", "רוטב רטבים קטשופ מיונז חרדל טבסקו חומץ רסק איולי עמבה"), ("סלטים, חומוס וטחינה", "חומוס טחינה סלט סלטי מטבוחה סחוג חריסה אריסה חציל"),
               ("זיתים וחמוצים", "זית זיתים זיתי חמוצים מלפפון_חמוץ צלפים"), ("ממרחים, ריבות ודבש", "ממרח ריבה ריבת דבש סילאן חמאת_בוטנים קונפיטור~"), ("שימורים", "שימורי שימורים תירס לבבות")],
    "spices": [("תבלינים", "תבלין פפריקה כמון כורכום קינמון אורגנו זעתר טימין רוזמרין קארי סומק פלפל_שחור"), ("אבקות מרק", "אבקת_מרק ציר")],
    "cereal": [("גרנולה", "גרנולה מוזלי"), ("שיבולת שועל", "שיבולת קוואקר"), ("דגנים", "קורנפלקס כריות דגני צ'יריוס")],
    "snacks": [("שוקולד", "שוקולד קינדר לינדט מילקה טבלת פררו"), ("עוגיות, וופלים ועוגות", "עוגיות עוגיית עוגה עוגת עוגות וופל וופלים ופל ופלים ביסקוויט~ ביסקויט~ אובליות אובלי מאפינס רוגעלך"),
               ("חטיפים מלוחים", "במבה ביסלי תן_צ'אפ תפוצ'יפס תפוציפס צ'יפס ציפס דוריטוס אפרופו פופקורן בייגלה פרינגלס חטיף חטיפי צ'יטוס"), ("אגוזים ופיצוחים", "אגוז אגוזי אגוזים שקד שקדים פקאן קשיו פיסטוק בוטן בוטנים גרעיני גרעינים חמניות פיצוחים"),
               ("סוכריות ומסטיקים", "סוכרי~ מסטיק~ גומי מרשמלו טופי לקקן לקקנים מנטוס"), ("פריכיות וקרקרים", "פריכי~ קרקר~ פתי~"), ("פירות יבשים", "צימוק צימוקים משמש חמוציות פירות_יבשים"), ("חלבה", "חלבה חלווה")],
    "coffee": [("קפה", "קפה נס נסקפה אספרסו"), ("קפסולות", "קפסול~ נספרסו"), ("תה וחליטות", "תה חליט~ ויסוצקי"), ("קקאו ושוקו", "קקאו אבקת_שוקו")],
    "drinks": [("מים וסודה", "מים מי סודה נביעות"), ("קולה ומוגזים", "קולה קוקה פפסי ספרייט פנטה שוופס סבן"), ("מיצים ונקטרים", "מיץ נקטר תפוזינה פריגת לימונדה"), ("תה קר", "אייס_תה פיוז פיוזטי נסטי"),
               ("אנרגיה", "אקסל רד_בול משקה_אנרגיה בלו XL"), ("סירופ ותרכיז", "סירופ תרכיז פטל")],
    "alcohol": [("יין", "יין יינות מרלו קברנה שרדונה פרוסקו קאווה"), ("בירה", "בירה בירת"), ("משקאות חריפים", "וודקה וויסקי ויסקי ליקר ערק רום ג'ין טקילה ברנדי אוזו")],
    "cleaning": [("כביסה", "כביסה מרכך אבקת_כביסה ג'ל_כביסה קפסולות_כביסה מ.כביסה אריאל סוד טייד סנו_מקסימה לנור"), ("כלים ומדיח", "נוזל_כלים פיירי טבליות_למדיח פיניש"),
                 ("ניקוי הבית", "אקונומיקה מנקה סנו ספריי תרסיס נוזל_רצפות מסיר קליר"), ("ספוגים ומטליות", "ספוג~ מטלי~ סקוצ' סקוטש כריות_קרצוף כפפות"), ("מטאטאים ומגבים", "מטאטא מגב יעה דלי סחבה מקל"),
                 ("ריח לבית", "מבשם מפיץ נר_ריחני")],
    "paper": [("נייר טואלט", "נייר_טואלט"), ("מגבות נייר וטישו", "מגבות_נייר מגבת_נייר טישו ממחטות מפיות"), ("חד פעמי", "צלחות צלחת כוסות כוס סכו~ מזלגות כפיות כפות סכינים קעריות"),
              ("שקיות ועטיפה", "שקיות שקית ניילון נייר_אפייה נייר_אפיה רדיד תבנית תבניות"), ("נרות וסוללות", "נרות נר סוללות סוללה גפרורים")],
    "care": [("שיער", "שמפו מרכך_שיער מסכת_שיער מסיכה צבע_שיער צבע_לשיער ג'ל_לשיער ווקס"), ("רחצה", "סבון אל_סבון ג'ל_רחצה תחליב_רחצה קרם_רחצה"), ("שיניים", "משחת מברשת_שיניים מי_פה חוט_דנטלי קיסמי"),
             ("דאודורנט ובושם", "דאודורנט דאו דאודורנט~ בושם אקס"), ("גילוח", "גילוח סכיני סכין_גילוח מכונת_גילוח קצף_גילוח"), ("קרמים", "קרם תחליב סרום"), ("היגיינה נשית", "תחבושות טמפונ~ פדים מגיני מגני תחתונית"),
             ("עזרה ראשונה וויטמינים", "פלסטר~ ויטמין~ טבליות כמוסות")],
    "baby": [("חיתולים", "חיתולי~ טיטול~"), ("מגבונים", "מגבונ~"), ("מזון לתינוק", "מטרנה סימילאק נוטרילון דייסת דייסה מחית גרבר"), ("אביזרים", "מוצץ מוצצים מוצצי בקבוק_תינוק נשכן")],
    "pets": [("כלבים", "דוגלי בונזו"), ("חתולים", "פריסקיז וויסקס לה_קט")],
    "home": [("כלי בית ומטבח", "קערת קערית קערות סיר סירי מחבת קסרול קומקום מזלג כפית כף מסננת קופסת קופסה קופסאות מיכל מאג ספל כוסיות מגש קנקן סכין צנצנת קרש פומפיה"),
             ("ביגוד", "פיגמ~ גרב~ בוקסר~ תחתונ~ תחתוני חולצ~ נעלי כפכפ~ כובע מכנס~ חליפת חזיי~ מכופתרת גופי~ טייץ חלוק"), ("טקסטיל", "שמיכ~ כרית מגבת מגבות סדין ציפית שטיח~ מחצלת מפת מפה"),
             ("חשמל ואלקטרוניקה", "מטען כבל רמקול אוזניות מגהץ מפצל נורת נורה מנורה מנורת מיקסר טוסטר בלנדר"), ("צעצועים ויצירה", "סביבון בובת בובה פאזל משחק צעצוע מכונית בלונים צבעי טושים מחברת עט עטים"),
             ("גינה ומנגל", "פחם פחמים מנגל עציץ אדמה חול_לגינה")],
}
CATS = [[k, label] for k, _, label in categories.CATS if k != "other"] + [["home", "בית, ביגוד ופנאי"], ["pets", "בעלי חיים"], ["other", "אחר"]]
CATS.insert(-1, CATS.pop(0))  # "other" stays the very last; fruit & vegetables last, as on the list: she buys them on the side

_PETS = re.compile(r"(?:^| )[לה]?(?:כלב|כלבים|חתול|חתולים|גור|גורים)(?: |$)|פריסקיז|פורינה|דוגלי|בונזו|וויסקס|פרו פלאן|(?:^| )לה קט(?: |$)|(?:^| )חול מתגבש")
# products the shared rules leave out ("אחר"): only for these, so nothing that has a category moves
_MORE = [(c, re.compile("(?:^| )[והבלמש]?(?:" + "|".join(ws.split()).replace("_", " ") + ")")) for c, ws in (
    ("dairy", "גיל_ אקטימל מנצ'גו פטה פרמזן לאבנה שוקו צאן עיזים"), ("meat", "סרוולד קורנדביף קישקע בקר שיפודי שישליק פרגי אסאדו צלי כנפיים אונטריב"),
    ("frozen", "בצק קובה פלאפל פילו קרטיב שלגון"), ("bread", "לחוח פרנה בייגל ציאבט מצות מצה"),
    ("canned", "פלחי ליפתן_ זית סחוג מטבוחה עמבה סלט לבבות משמשים"), ("spices", "זעתר רוזמרין קארי סומק הל ציפורן"),
    ("snacks", "בפלות תפו נאצ בישקוט טוב_טעם מקופלת קרנצ קרמוגית דובשני מייק אגוז שקד פקאן בוטן צימוק ופל חלווה לקקן ביסקויט אובלי גרעיני חמניות קראנץ פרוטאין חמוציות מנטוס דובדבן"),
    ("dry", "לזניה קדאיף שומשום חיטה קורנפלור גריסי סויה קוקוס אפונת פול תמצית וניל קרוטונ פרג קטנית סוכרזית"), ("cereal", "קוואקר דגנ"),
    ("cleaning", "טואלט גאון מבשם מטאטא מ.כביסה יעה דלי סחבה מפיץ אלסבון מרסס אריאל קרצוף כפפות רצפה"), ("baby", "פטמ נשכן מחית גרבר"),
    ("care", "שטיפת מולטי מגנזיום אציטון תוסף פלסטר מברשת אקס אלוורה גרנייה משחת קיסמי שיניים לשיער שיער"), ("paper", "נייר רדיד מפית ליפתן לפתני גביע נרוני קסמים סוללת"),
    ("home", "פיגמ גרב בוקסר תחתונ חולצ נעל כפכפ כובע מכנס חליפת חזיי מכופתרת גופי שמיכ כרית מגבת סדין שטיח מחצלת קסרול קומקום מזלג כפית כף_ "
             "קער קופס מיכל אחסון נירוסטה חימום מגהץ מטען כבל רמקול אוזניות אייפון עציץ אופניים בלונ סביבון סיליקון מסננת ידית ערכת צעצוע בובה "
             "בובת מכונית משחק פאזל ספר_ מחברת עט_ טוש צבעי פחם מצית כוסיות מאג משטח מנור פח_ גינה כלי סט_ מתלה וו_ זכוכית פלסטיק"),
)]


def _head(words: str) -> str:
    return "|".join(re.escape(w.replace("_", " ").strip("~")) + ("" if w.endswith("~") else "(?= |$)") for w in words.split())


def _norm(name: str) -> str:
    n = re.sub(r'["`״׳\u200e\u200f?]', "", (name or "").lower())
    n = re.sub(r"^[^-–]{2,16} [-–] ?(?=[^-–]{6})", "", n)  # the maker before a dash: "עלית - חטיף"
    n = re.sub(r" דגם \S+", " ", " ".join(re.sub(r"[-–,()*]", " ", n).split()))
    return re.sub(r"^(?:בדצ |מארז |זוג |צמד |סט |שלישיי?ת |רביעיי?ת |חמישיי?ת |שישיי?[תה] |מיני |\d+ )+", "", n)


# all first words in one pattern: named by position, so 16,000 products take a moment
_ALL = [(cat, label, words) for cat, rows in _SHELVES.items() for label, words in rows]
_FIRST = re.compile("^(?:" + "|".join(f"(?P<g{i}>{_head(w)})" for i, (_, _, w) in enumerate(_ALL)) + ")")
_ANY = {cat: [(label, re.compile(f"(?:^| )(?:{_head(w)})")) for label, w in rows] for cat, rows in _SHELVES.items()}
# names that mislead: checked before the shelves
_BEFORE = [(c, l, re.compile(p)) for c, l, p in (
    ("care", "שיער", r"מרכך (?:ל?שיער)|שמפו"),
    ("cleaning", "כביסה", r"קפסול\S* .*(?:אריאל|ג'?ל|סנו|טייד|פרסיל|כביסה)"), ("cleaning", "כלים ומדיח", r"קפסול\S* .*(?:מדיח|פיירי|פיניש)"),
    ("cleaning", "ספוגים ומטליות", r"כריות קרצוף|כרית קרצוף"), ("snacks", "חטיפים מלוחים", r"תן צ'?אפ"),
    ("alcohol", "משקאות חריפים", r"ווקר|ג'?ק דניאלס|שיבא?ס |מקאלן|גלנפידיך|סינגל מאלט|סקוטי"), ("alcohol", "בירה", r"גולדסטאר|היינקן|הייניקן|קרלסברג|מכבי \d"),
    ("spices", "תבלינים", r"^פלפל (?:שחור|לבן|אנגלי)|^שום (?:גבישי|טחון|אבקת)|^תבלין"), ("frozen", "ירקות קפואים", r"^(?:טבעות בצל|(?:כדורי )?תפוח\S* אדמה .*(?:ציפוי|פריך))"),
    ("snacks", "עוגיות, וופלים ועוגות", r"קקס(?: |$)"), ("snacks", "שוקולד", r"ביצ\S* (?:סופרייז|הפתעה|קינדר)"), ("dry", "פסטה ואטריות", r"אטריות ביצים"),
    ("dry", "קמח ואפייה", r"פודינג אינסטנט"), ("canned", "ממרחים, ריבות ודבש", r"ריבת חלב (?:\d|$)|^ריבת חלב"), ("dairy", "תחליפי חלב וטופו", r"^חלב קוקוס"),
    ("canned", "ממרחים, ריבות ודבש", r"^חמאת (?:בוטנים|שקדים|קשיו)"),
)]
# a "vegetable" or "fruit" that isn't fresh: a salad, a drink, a sweet…
_NOT_FRESH = [(c, re.compile(p)) for c, p in (
    ("drinks", r"מוגז|משקה|תפוזינה|נקטר|מיץ|\d ?ליטר|\d ?ל(?: |$)|\d ?מל(?: |$)"), ("cleaning", r"סיף|נוזל|לניקוי"),
    ("snacks", r"מיובש|ללתס|לל?ת |וופל|בפלות|ג'?לי |יוגטה|גודיס|בטעם|ממולאים|קראנץ|פיצוחים"), ("dairy", r"סימפוניה|גבינ|שומן"),
    ("dry", r"רביולי|טורטליני|ניוקי"), ("canned", r"קלוי|כתוש|במיונז|(?:^| )סלטי?(?: |$)|חומוס|טחינה|מרוסק|קוביות|חמוץ|אחלה|יכין|לזיגלב|אסלי|כבוש|מרינד"),
    ("frozen", r"(?<!תות )(?:^| )(?:ב?שדה|קרחוני|סנפרוסט)(?: |$)|ציפוי"),
)]
_MEAT = re.compile(r"טלה|בקר|כבש|עוף|צלעות|אונטרי|אוסובוקו|מנצס|בריסקט|צוואר|שומן|הודו|עגל|מקרל|אסאדו|פרגי|לשון|פיקניה|שריר|נתח")
_ENDS_WITH_SIZE = re.compile(r"""\d ?(?:ק"ג|קג|ק״ג|גרם|גר'?|ג'?|ליטר|מ"ל|מל)$""")
_MILK = re.compile(r"(?:^| )חלב (?:טרי|עמיד|מועשר|דל|מלא|עז|עיזים|כבש|ללא|נטול|מפוסטר|\d)(?!.*(?:גבינ|יוגורט|מעדן|פודינג|ריבת))")  # "ריבת חלב", "גוש חלב" aren't milk
_NO_PRODUCT = re.compile(r"מי?חזור אריז|פי?קדון")
_FROZEN = re.compile(r"(?:^| )(?:קפוא|קפואה|קפואים|קפואות|מוקפא|מוקפאת|מוקפאים|סנפרוסט)(?: |$)")
_CANNED = re.compile(r"שימור|במלח|בחומץ|בשמן|בציר|חמוצ|כבוש")


def place(name: str, weighted: bool = False) -> tuple[str, str]:
    """(category, shelf inside it or "")."""
    n = _norm(name)
    if _PETS.search(n):
        return "pets", "חתולים" if "חתול" in n or "פריסקיז" in n else "כלבים" if "כלב" in n else ""
    for c, l, p in _BEFORE:
        if p.search(n):
            return c, l
    m = _FIRST.match(n)
    cat = label = ""
    if m:
        cat, label, _ = _ALL[int(m.lastgroup[1:])]
    if not cat:
        cat = categories.categorize(n, weighted)
        if weighted and cat == "produce" and _MEAT.search(n):
            cat = "meat"
        if cat == "other":
            cat = next((c for c, r in _MORE if r.search(n)), "other")
    if _FROZEN.search(n) and cat in ("meat", "produce", "bread", "dry", "canned"):
        cat, label = "frozen", ""
    elif cat == "produce" and _CANNED.search(n):
        cat, label = "canned", ""
    elif cat == "produce":
        cat, label = next(((c, "") for c, p in _NOT_FRESH if p.search(n) and not (weighted and c in ("drinks", "dairy"))), (cat, label))
    if not label:
        label = next((l for l, r in _ANY.get(cat, []) if r.search(n) and (l != "חלב" or _MILK.search(n))), "")
    return cat, label


_CACHE: dict[tuple, tuple[tuple, list]] = {}
_LOCK = threading.Lock()


def _load(chain: str, sid: int, club: bool) -> list[dict]:
    """Everything the branch sells, prepared once and kept for the last few branches (until new prices or a new hour)."""
    db = service.open_db()
    key, version = (chain, sid, club), (service.prices_version(db), datetime.now().strftime("%Y-%m-%d %H"))
    with _LOCK:
        hit = _CACHE.pop(key, None)
        if not hit or hit[0] != version:
            hit = (version, _make(db, chain, sid, club))
        _CACHE[key] = hit
        while len(_CACHE) > 3:
            _CACHE.pop(next(iter(_CACHE)))
    return hit[1]


def _make(db, chain: str, sid: int, club: bool) -> list[dict]:
    products.ensure(db)
    twins = {r[0] for r in db.conn.execute("SELECT short FROM code_alias WHERE chain = ?", (chain,))}
    rows = [r for r in db.conn.execute("SELECT item_code, name, manufacturer, price, is_weighted FROM prices WHERE chain = ? AND store_id = ?",
                                       (chain, sid)) if r["price"] and r["price"] > 0 and r["item_code"] not in twins]
    codes = [r["item_code"] for r in rows]
    base = {}
    for i in range(0, len(codes), 5000):
        base.update(products.info(db, codes[i:i + 5000]))
    deals = promos.load(db, codes, {(chain, sid)}, club)
    out, seen = [], set()
    for r in rows:
        code, price, weighted = r["item_code"], r["price"], bool(r["is_weighted"])
        # codes the chain gives by itself mean other products elsewhere: its own name, and no barcode to compare by
        own = weighted or len(code) < 8 or code.startswith("7290000000")
        b = {} if own else base.get(code) or {}
        name, raw = b.get("name") or products.clean_name(r["name"], chain), " ".join(r["name"].split())
        if not b.get("size") and len(raw) > len(name) and raw.startswith(name) and _ENDS_WITH_SIZE.search(raw):
            name = raw  # "קינואה הנמל 1.2 ק"ג" looked cut at its end, but it is whole
        if not name or _NO_PRODUCT.search(name) or (own and (normalize(name), price) in seen):
            continue
        if own:
            seen.add((normalize(name), price))
        size = b.get("size") or ""
        good = {(chain, sid, code): [d for d in deals.get((chain, sid, code), [])
                                     if promos.fits_size(d.description, b.get("base_qty"), b.get("base_kind"))]}
        deal = service._best_area_deal(good, code, {(chain, sid): price})
        if deal and deal["unit"] >= price - 0.005:
            deal = None
        cat, shelf = place(name, weighted)
        brand = b.get("brand") or ""
        # sold by weight, or a code of the chain itself: kept on the list by name, so every chain can match it
        by_name = weighted or len(code) < 8
        out.append({"item_code": "" if by_name else code, "name": name, "brand": brand, "size": size, "weighted": weighted, "min": price,
                    "deal": deal, "unit": None if weighted else products.unit_price(deal["unit"] if deal else price, b.get("base_qty"), b.get("base_kind")),
                    "_code": code, "_cat": cat, "_shelf": shelf, "_name": normalize(name),
                    "_hay": " " + " ".join(stem(t) for t in tokens(f"{name} {r['name']} {brand}")) + " "})
    return out


def _by_text(rows: list[dict], query: str) -> list[dict]:
    """Every product with these words in its name; the ones that ARE it before the ones that contain it."""
    q = query.strip()
    if q.isdigit() and len(q) >= 6:
        return [r for r in rows if r["_code"] == q.lstrip("0")]
    words = tokens(q)
    toks = [stem(t) for t in words]
    if not toks:
        return rows
    # short words must start a word, so "תה" is not found inside others
    hit = [r for r in rows if all((t if len(t) > 3 else " " + t) in r["_hay"] for t in toks)]
    first = lambda r: 0 if r["_name"].split()[:1] == words[:1] else 1 if r["_name"].startswith(toks[0]) else 2 if (" " + toks[0]) in r["_hay"] else 3
    return sorted(hit, key=lambda r: (first(r), r["_name"]))


def browse(chain: str, store_id: int, query: str = "", cat: str = "", shelf: str = "", deal: bool = False, sort: str = "",
           offset: int = 0, limit: int = 40, club: bool = False) -> dict:
    service.check_chains([chain])
    all_rows = rows = _load(chain, int(store_id), club)
    if query.strip():
        rows = _by_text(rows, query)
    on_sale = sum(1 for r in rows if r["deal"])
    if deal:
        rows = [r for r in rows if r["deal"]]
    cats: dict[str, int] = {}
    for r in rows:
        cats[r["_cat"]] = cats.get(r["_cat"], 0) + 1
    if cat:
        rows = [r for r in rows if r["_cat"] == cat]
    shelves: dict[str, int] = {}
    if cat:
        for r in rows:
            if r["_shelf"]:
                shelves[r["_shelf"]] = shelves.get(r["_shelf"], 0) + 1
        if shelf:
            rows = [r for r in rows if r["_shelf"] == shelf]
    now = lambda r: r["deal"]["unit"] if r["deal"] else r["min"]
    if sort == "price":
        rows = sorted(rows, key=now)
    elif sort == "unit":  # ₪ per 100 g and per piece aren't comparable: the measure most of them use comes first
        pers = [r["unit"]["per"] for r in rows if r["unit"]]
        per = max(set(pers), key=pers.count) if pers else ""
        rows = sorted(rows, key=lambda r: (0 if r["unit"] and r["unit"]["per"] == per else 1 if r["unit"] else 2, r["unit"]["value"] if r["unit"] else now(r)))
    elif not query.strip():  # the shelves in their order, each by name: the same products side by side
        order = {(c, l): i for i, (c, l, _) in enumerate(_ALL)}
        rows = sorted(rows, key=lambda r: (order.get((r["_cat"], r["_shelf"]), 999), r["_name"]))
    names = [l for l, _ in _SHELVES.get(cat, [])]
    return {"total": len(rows), "all": len(all_rows), "on_sale": on_sale,
            "cats": [[k, label, cats[k]] for k, label in CATS if cats.get(k)],
            "shelves": [[l, shelves[l]] for l in names if shelves.get(l)],
            "items": [{k: v for k, v in r.items() if k[0] != "_"} for r in rows[offset:offset + limit]]}


def stores(city_names: list[str]) -> list[dict]:
    """The branches in her cities, with how many products each one has prices for, and from when."""
    db = service.open_db()
    out = []
    for s in geo.near_stores(city_names):
        k = (s["chain"], s["store_id"])
        n = db.conn.execute("SELECT count(*) FROM prices WHERE chain = ? AND store_id = ?", k).fetchone()[0]
        if n:
            out.append({**s, "n": n, "at": db.fetched_at(*k)})
    return out
