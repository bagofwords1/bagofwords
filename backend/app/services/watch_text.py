"""Watch messages for chat and email, in the organization's language.

The app shows its own wording from locales/*.json; these are for messages
rendered on the server. Adding a locale: copy a block and translate it.
"""
from __future__ import annotations

from typing import Any, Optional

STRINGS = {
    "en": {
        "run_limit": "The prompt already ran {n} times in the last 24 hours, so it did not run by itself.",
        "tripped": "{name} tripped", "reminder": "{name} is still tripped", "normal": "{name} is back to normal",
        "problem": "{name} can't be checked", "no_data": "{name} has no data", "run_done": "{name}: the prompt finished",
        "shared": "{actor} shared a watch with you", "shared_body": "Turn on “{name}” to be told when it trips.",
        "value": "{column} is {value}", "empty": "empty", "rows": "{count} rows match", "row": "1 row matches",
        "watching": "Watching for: {rule}.", "has_rows": "any rows", "all": "and", "any": "or",
        "lt": "{c} below {v}", "gt": "{c} above {v}", "eq": "{c} is {v}", "ne": "{c} is not {v}",
        "contains": "{c} contains {v}", "not_contains": "{c} does not contain {v}",
        "older_than_days": "{c} older than {v} days", "older_than_hours": "{c} older than {v} hours",
        "before": "{c} before {v}", "after": "{c} after {v}", "is_true": "{c} is true", "is_false": "{c} is false",
        "problem_body": "The last 3 checks gave no answer. It keeps trying and tells you when it works again.",
        "open": "Open the watch", "run": "Run the prompt", "open_run": "Open the session",
    },
    "es": {
        "run_limit": "El prompt ya se ejecutó {n} veces en las últimas 24 horas, así que no se ejecutó solo.",
        "tripped": "{name} se activó", "reminder": "{name} sigue activada", "normal": "{name} volvió a la normalidad",
        "problem": "{name} no se puede comprobar", "no_data": "{name} no tiene datos", "run_done": "{name}: el prompt terminó",
        "shared": "{actor} compartió una vigilancia contigo", "shared_body": "Activa «{name}» para recibir un aviso cuando se cumpla.",
        "value": "{column} es {value}", "empty": "vacío", "rows": "{count} filas coinciden", "row": "1 fila coincide",
        "watching": "Se vigila: {rule}.", "has_rows": "cualquier fila", "all": "y", "any": "o",
        "lt": "{c} por debajo de {v}", "gt": "{c} por encima de {v}", "eq": "{c} es {v}", "ne": "{c} no es {v}",
        "contains": "{c} contiene {v}", "not_contains": "{c} no contiene {v}",
        "older_than_days": "{c} con más de {v} días", "older_than_hours": "{c} con más de {v} horas",
        "before": "{c} antes de {v}", "after": "{c} después de {v}", "is_true": "{c} es verdadero", "is_false": "{c} es falso",
        "problem_body": "Las últimas 3 comprobaciones no dieron respuesta. Se seguirá intentando.",
        "open": "Abrir la vigilancia", "run": "Ejecutar el prompt", "open_run": "Abrir la sesión",
    },
    "he": {
        "run_limit": "הפרומפט כבר רץ {n} פעמים ב-24 השעות האחרונות, ולכן לא רץ אוטומטית.",
        "tripped": "{name}: התנאי התקיים", "reminder": "{name}: התנאי עדיין מתקיים", "normal": "{name} חזר לשגרה",
        "problem": "לא ניתן לבדוק את {name}", "no_data": "אין נתונים עבור {name}", "run_done": "{name}: הפרומפט הסתיים",
        "shared": "{actor} שיתף איתך מעקב", "shared_body": "הפעלת „{name}” תשלח לך הודעה כשהתנאי מתקיים.",
        "value": "{column} הוא {value}", "empty": "ריק", "rows": "{count} שורות תואמות", "row": "שורה אחת תואמת",
        "watching": "במעקב אחר: {rule}.", "has_rows": "שורות כלשהן", "all": "וגם", "any": "או",
        "lt": "{c} מתחת ל-{v}", "gt": "{c} מעל {v}", "eq": "{c} הוא {v}", "ne": "{c} אינו {v}",
        "contains": "{c} מכיל {v}", "not_contains": "{c} אינו מכיל {v}",
        "older_than_days": "{c} ישן מ-{v} ימים", "older_than_hours": "{c} ישן מ-{v} שעות",
        "before": "{c} לפני {v}", "after": "{c} אחרי {v}", "is_true": "{c} נכון", "is_false": "{c} לא נכון",
        "problem_body": "3 הבדיקות האחרונות לא החזירו תשובה. הבדיקות ימשיכו כרגיל.",
        "open": "פתיחת המעקב", "run": "הרצת הפרומפט", "open_run": "פתיחת הסשן",
    },
    "fr": {
        "run_limit": "Le prompt a déjà été lancé {n} fois ces dernières 24 heures, il n'a donc pas été lancé automatiquement.",
        "tripped": "{name} s'est déclenchée", "reminder": "{name} est toujours déclenchée", "normal": "{name} est revenue à la normale",
        "problem": "{name} ne peut pas être vérifiée", "no_data": "{name} n'a pas de données", "run_done": "{name} : le prompt est terminé",
        "shared": "{actor} a partagé une surveillance avec vous", "shared_body": "Activez « {name} » pour être prévenu quand elle se déclenche.",
        "value": "{column} vaut {value}", "empty": "vide", "rows": "{count} lignes correspondent", "row": "1 ligne correspond",
        "watching": "Surveille : {rule}.", "has_rows": "au moins une ligne", "all": "et", "any": "ou",
        "lt": "{c} inférieur à {v}", "gt": "{c} supérieur à {v}", "eq": "{c} est {v}", "ne": "{c} n'est pas {v}",
        "contains": "{c} contient {v}", "not_contains": "{c} ne contient pas {v}",
        "older_than_days": "{c} date de plus de {v} jours", "older_than_hours": "{c} date de plus de {v} heures",
        "before": "{c} avant {v}", "after": "{c} après {v}", "is_true": "{c} est vrai", "is_false": "{c} est faux",
        "problem_body": "Les 3 dernières vérifications n'ont pas donné de réponse. Les essais continuent.",
        "open": "Ouvrir la surveillance", "run": "Lancer le prompt", "open_run": "Ouvrir la session",
    },
    "sv": {
        "run_limit": "Prompten har redan körts {n} gånger de senaste 24 timmarna, så den kördes inte automatiskt.",
        "tripped": "{name} har löst ut", "reminder": "{name} är fortfarande utlöst", "normal": "{name} är åter normal",
        "problem": "{name} kan inte kontrolleras", "no_data": "{name} saknar data", "run_done": "{name}: prompten är klar",
        "shared": "{actor} delade en bevakning med dig", "shared_body": "Slå på ”{name}” för att få veta när den löser ut.",
        "value": "{column} är {value}", "empty": "tom", "rows": "{count} rader matchar", "row": "1 rad matchar",
        "watching": "Bevakar: {rule}.", "has_rows": "några rader", "all": "och", "any": "eller",
        "lt": "{c} under {v}", "gt": "{c} över {v}", "eq": "{c} är {v}", "ne": "{c} är inte {v}",
        "contains": "{c} innehåller {v}", "not_contains": "{c} innehåller inte {v}",
        "older_than_days": "{c} äldre än {v} dagar", "older_than_hours": "{c} äldre än {v} timmar",
        "before": "{c} före {v}", "after": "{c} efter {v}", "is_true": "{c} är sant", "is_false": "{c} är falskt",
        "problem_body": "De senaste 3 kontrollerna gav inget svar. Försöken fortsätter.",
        "open": "Öppna bevakningen", "run": "Kör prompten", "open_run": "Öppna sessionen",
    },
    "ar": {
        "run_limit": "نُفِّذ الطلب {n} مرات خلال آخر 24 ساعة، لذلك لم يُنفَّذ تلقائيًا.",
        "tripped": "{name}: تحقق الشرط", "reminder": "{name}: الشرط ما زال متحققًا", "normal": "عاد {name} إلى الوضع الطبيعي",
        "problem": "يتعذر فحص {name}", "no_data": "لا توجد بيانات في {name}", "run_done": "{name}: اكتمل تنفيذ الطلب",
        "shared": "شارك {actor} مراقبة معك", "shared_body": "فعّل «{name}» ليصلك تنبيه عند تحقق الشرط.",
        "value": "{column} يساوي {value}", "empty": "فارغ", "rows": "{count} صفوف مطابقة", "row": "صف واحد مطابق",
        "watching": "يراقب: {rule}.", "has_rows": "أي صفوف", "all": "و", "any": "أو",
        "lt": "{c} أقل من {v}", "gt": "{c} أكبر من {v}", "eq": "{c} يساوي {v}", "ne": "{c} لا يساوي {v}",
        "contains": "{c} يحتوي على {v}", "not_contains": "{c} لا يحتوي على {v}",
        "older_than_days": "{c} أقدم من {v} يوم", "older_than_hours": "{c} أقدم من {v} ساعة",
        "before": "{c} قبل {v}", "after": "{c} بعد {v}", "is_true": "{c} صحيح", "is_false": "{c} خاطئ",
        "problem_body": "لم تُرجع آخر 3 فحوصات نتيجة. ستستمر المحاولات.",
        "open": "فتح المراقبة", "run": "تنفيذ الطلب", "open_run": "فتح الجلسة",
    },
    "ru": {
        "run_limit": "За последние 24 часа промпт уже запускался {n} раз, поэтому автоматически он не запущен.",
        "tripped": "{name}: условие сработало", "reminder": "{name}: условие всё ещё выполняется", "normal": "{name}: снова в норме",
        "problem": "{name}: не удаётся проверить", "no_data": "{name}: нет данных", "run_done": "{name}: промпт выполнен",
        "shared": "{actor} поделился(-ась) с вами наблюдением", "shared_body": "Включите «{name}», чтобы получать уведомления.",
        "value": "{column}: {value}", "empty": "пусто", "rows": "Подходящих строк: {count}", "row": "Подходит 1 строка",
        "watching": "Условие: {rule}.", "has_rows": "есть строки", "all": "и", "any": "или",
        "lt": "{c} ниже {v}", "gt": "{c} выше {v}", "eq": "{c} равно {v}", "ne": "{c} не равно {v}",
        "contains": "{c} содержит {v}", "not_contains": "{c} не содержит {v}",
        "older_than_days": "{c} старше {v} дн.", "older_than_hours": "{c} старше {v} ч.",
        "before": "{c} раньше {v}", "after": "{c} позже {v}", "is_true": "{c}: да", "is_false": "{c}: нет",
        "problem_body": "Последние 3 проверки не дали ответа. Попытки продолжаются.",
        "open": "Открыть наблюдение", "run": "Запустить промпт", "open_run": "Открыть сеанс",
    },
    "de": {
        "run_limit": "Der Prompt lief in den letzten 24 Stunden bereits {n} Mal und wurde deshalb nicht automatisch gestartet.",
        "tripped": "{name} hat ausgelöst", "reminder": "{name} ist weiterhin ausgelöst", "normal": "{name} ist wieder normal",
        "problem": "{name} kann nicht geprüft werden", "no_data": "{name} hat keine Daten", "run_done": "{name}: Der Prompt ist fertig",
        "shared": "{actor} hat eine Überwachung mit Ihnen geteilt", "shared_body": "Schalten Sie „{name}“ ein, um benachrichtigt zu werden.",
        "value": "{column} ist {value}", "empty": "leer", "rows": "{count} Zeilen treffen zu", "row": "1 Zeile trifft zu",
        "watching": "Überwacht wird: {rule}.", "has_rows": "beliebige Zeilen", "all": "und", "any": "oder",
        "lt": "{c} unter {v}", "gt": "{c} über {v}", "eq": "{c} ist {v}", "ne": "{c} ist nicht {v}",
        "contains": "{c} enthält {v}", "not_contains": "{c} enthält nicht {v}",
        "older_than_days": "{c} älter als {v} Tage", "older_than_hours": "{c} älter als {v} Stunden",
        "before": "{c} vor {v}", "after": "{c} nach {v}", "is_true": "{c} ist wahr", "is_false": "{c} ist falsch",
        "problem_body": "Die letzten 3 Prüfungen ergaben keine Antwort. Es wird weiter versucht.",
        "open": "Überwachung öffnen", "run": "Prompt ausführen", "open_run": "Sitzung öffnen",
    },
    "pt": {
        "run_limit": "O prompt já foi executado {n} vezes nas últimas 24 horas, por isso não foi executado automaticamente.",
        "tripped": "{name} disparou", "reminder": "{name} continua disparado", "normal": "{name} voltou ao normal",
        "problem": "Não é possível verificar {name}", "no_data": "{name} não tem dados", "run_done": "{name}: o prompt terminou",
        "shared": "{actor} compartilhou uma vigilância com você", "shared_body": "Ative «{name}» para receber um aviso quando disparar.",
        "value": "{column} é {value}", "empty": "vazio", "rows": "{count} linhas correspondem", "row": "1 linha corresponde",
        "watching": "Vigiando: {rule}.", "has_rows": "quaisquer linhas", "all": "e", "any": "ou",
        "lt": "{c} abaixo de {v}", "gt": "{c} acima de {v}", "eq": "{c} é {v}", "ne": "{c} não é {v}",
        "contains": "{c} contém {v}", "not_contains": "{c} não contém {v}",
        "older_than_days": "{c} com mais de {v} dias", "older_than_hours": "{c} com mais de {v} horas",
        "before": "{c} antes de {v}", "after": "{c} depois de {v}", "is_true": "{c} é verdadeiro", "is_false": "{c} é falso",
        "problem_body": "As últimas 3 verificações não deram resposta. As tentativas continuam.",
        "open": "Abrir a vigilância", "run": "Executar o prompt", "open_run": "Abrir a sessão",
    },
    "it": {
        "run_limit": "Il prompt è già stato eseguito {n} volte nelle ultime 24 ore, quindi non è partito da solo.",
        "tripped": "{name} è scattato", "reminder": "{name} è ancora scattato", "normal": "{name} è tornato alla normalità",
        "problem": "Impossibile controllare {name}", "no_data": "{name} non ha dati", "run_done": "{name}: il prompt è terminato",
        "shared": "{actor} ha condiviso un monitoraggio con te", "shared_body": "Attiva «{name}» per ricevere un avviso quando scatta.",
        "value": "{column} è {value}", "empty": "vuoto", "rows": "{count} righe corrispondono", "row": "1 riga corrisponde",
        "watching": "Monitora: {rule}.", "has_rows": "qualsiasi riga", "all": "e", "any": "o",
        "lt": "{c} sotto {v}", "gt": "{c} sopra {v}", "eq": "{c} è {v}", "ne": "{c} non è {v}",
        "contains": "{c} contiene {v}", "not_contains": "{c} non contiene {v}",
        "older_than_days": "{c} più vecchio di {v} giorni", "older_than_hours": "{c} più vecchio di {v} ore",
        "before": "{c} prima di {v}", "after": "{c} dopo {v}", "is_true": "{c} è vero", "is_false": "{c} è falso",
        "problem_body": "Gli ultimi 3 controlli non hanno dato risposta. I tentativi continuano.",
        "open": "Apri il monitoraggio", "run": "Esegui il prompt", "open_run": "Apri la sessione",
    },
}


def text(locale: Optional[str], key: str, **params: Any) -> str:
    s = (STRINGS.get(locale or "en") or STRINGS["en"]).get(key) or STRINGS["en"][key]
    for name, value in params.items():  # not str.format: a title may hold braces
        s = s.replace("{" + name + "}", str(value))
    return s


def _isolated(locale: Optional[str], v: str) -> str:
    """A name or value from the data keeps its place in a right-to-left sentence."""
    return f"\u2068{v}\u2069" if (locale or "en") in ("he", "ar") else v


def number(v: Any) -> str:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return str(v)
    return f"{v:,.6g}" if isinstance(v, float) and abs(v) < 1e6 else f"{v:,}"


def rule(locale: Optional[str], r: dict) -> str:
    if r.get("has_rows"):
        return text(locale, "has_rows")
    parts = []
    for c in r.get("conditions") or []:
        key = f"older_than_{c.get('unit') or 'days'}" if c["op"] == "older_than" else c["op"]
        parts.append(text(locale, key, c=_isolated(locale, c["column"]), v=_isolated(locale, number(c.get("value")))))
    return f" {text(locale, 'all' if r.get('match', 'all') == 'all' else 'any')} ".join(parts)


def value(locale: Optional[str], v: Optional[dict]) -> str:
    v = v or {}
    parts = [text(locale, "value", column=_isolated(locale, i["column"]),
                  value=text(locale, "empty") if i["value"] is None else _isolated(locale, number(i["value"])))
             for i in v.get("items") or []]
    n = v.get("matched_rows") or 0
    if n and (n > 1 or not parts):
        parts.append(text(locale, "row") if n == 1 else text(locale, "rows", count=n))
    return ", ".join(parts)
