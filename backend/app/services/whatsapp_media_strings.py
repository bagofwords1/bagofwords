"""Localized lines for photos, voice and unsupported messages on WhatsApp.

``status_locale`` (teams_status_strings) picks the language: the script of
what the person wrote, else the organization's locale.
"""
from __future__ import annotations

from app.services.teams_status_strings import status_locale

STRINGS = {
    "en": {
        "unsupported": "I can't read this type of message yet. Please send text or a photo.",
        "voice_failed": "I couldn't make out your voice message. Please send it again or type your question.",
        "download_failed": "I couldn't download your photo. Please send it again.",
        "photo_only": "Sent a photo without text.",
        "some_failed": "({n} photo(s) could not be downloaded)",
        "too_many": "({n} more photo(s) were left out; the limit is {limit} per message)",
    },
    "es": {
        "unsupported": "Todavía no puedo leer este tipo de mensaje. Envía texto o una foto.",
        "voice_failed": "No pude entender tu mensaje de voz. Envíalo de nuevo o escribe tu pregunta.",
        "download_failed": "No pude descargar tu foto. Envíala de nuevo.",
        "photo_only": "Envió una foto sin texto.",
        "some_failed": "(No se pudieron descargar {n} foto(s))",
        "too_many": "(Se omitieron {n} foto(s) más; el límite es {limit} por mensaje)",
    },
    "he": {
        "unsupported": "אני עדיין לא יכול לקרוא הודעות מסוג זה. אפשר לשלוח טקסט או תמונה.",
        "voice_failed": "לא הצלחתי להבין את ההודעה הקולית. אפשר לשלוח אותה שוב או לכתוב את השאלה.",
        "download_failed": "לא הצלחתי להוריד את התמונה. אפשר לשלוח אותה שוב?",
        "photo_only": "נשלחה תמונה ללא טקסט.",
        "some_failed": "(תמונות שלא ניתן היה להוריד: {n})",
        "too_many": "(תמונות נוספות שהושמטו: {n}; המגבלה היא {limit} להודעה)",
    },
    "fr": {
        "unsupported": "Je ne peux pas encore lire ce type de message. Envoyez du texte ou une photo.",
        "voice_failed": "Je n'ai pas pu comprendre votre message vocal. Renvoyez-le ou écrivez votre question.",
        "download_failed": "Je n'ai pas pu télécharger votre photo. Veuillez la renvoyer.",
        "photo_only": "Photo envoyée sans texte.",
        "some_failed": "({n} photo(s) n'ont pas pu être téléchargées)",
        "too_many": "({n} photo(s) supplémentaires ignorées ; la limite est de {limit} par message)",
    },
    "sv": {
        "unsupported": "Jag kan inte läsa den här typen av meddelande än. Skicka text eller ett foto.",
        "voice_failed": "Jag kunde inte uppfatta ditt röstmeddelande. Skicka det igen eller skriv din fråga.",
        "download_failed": "Jag kunde inte ladda ner ditt foto. Skicka det igen.",
        "photo_only": "Skickade ett foto utan text.",
        "some_failed": "({n} foto(n) kunde inte laddas ner)",
        "too_many": "({n} foto(n) till utelämnades; gränsen är {limit} per meddelande)",
    },
    "ar": {
        "unsupported": "لا يمكنني قراءة هذا النوع من الرسائل بعد. يرجى إرسال نص أو صورة.",
        "voice_failed": "تعذر عليّ فهم رسالتك الصوتية. يرجى إرسالها مرة أخرى أو كتابة سؤالك.",
        "download_failed": "تعذر تنزيل صورتك. يرجى إرسالها مرة أخرى.",
        "photo_only": "تم إرسال صورة بدون نص.",
        "some_failed": "(صور تعذر تنزيلها: {n})",
        "too_many": "(صور إضافية تم استبعادها: {n}؛ الحد الأقصى {limit} لكل رسالة)",
    },
    "ru": {
        "unsupported": "Я пока не умею читать такие сообщения. Отправьте текст или фото.",
        "voice_failed": "Не удалось разобрать голосовое сообщение. Отправьте его ещё раз или напишите вопрос текстом.",
        "download_failed": "Не удалось загрузить фото. Отправьте его ещё раз.",
        "photo_only": "Отправлено фото без текста.",
        "some_failed": "(Не удалось загрузить фото: {n})",
        "too_many": "(Пропущено лишних фото: {n}; лимит — {limit} на сообщение)",
    },
    "de": {
        "unsupported": "Diese Art von Nachricht kann ich noch nicht lesen. Bitte senden Sie Text oder ein Foto.",
        "voice_failed": "Ich konnte Ihre Sprachnachricht nicht verstehen. Bitte senden Sie sie erneut oder schreiben Sie Ihre Frage.",
        "download_failed": "Ihr Foto konnte nicht heruntergeladen werden. Bitte senden Sie es erneut.",
        "photo_only": "Foto ohne Text gesendet.",
        "some_failed": "({n} Foto(s) konnten nicht heruntergeladen werden)",
        "too_many": "({n} weitere Foto(s) ausgelassen; das Limit ist {limit} pro Nachricht)",
    },
    "pt": {
        "unsupported": "Ainda não consigo ler este tipo de mensagem. Envie texto ou uma foto.",
        "voice_failed": "Não consegui entender sua mensagem de voz. Envie-a novamente ou escreva sua pergunta.",
        "download_failed": "Não consegui baixar sua foto. Envie-a novamente.",
        "photo_only": "Enviou uma foto sem texto.",
        "some_failed": "(Não foi possível baixar {n} foto(s))",
        "too_many": "(Mais {n} foto(s) foram ignoradas; o limite é {limit} por mensagem)",
    },
    "it": {
        "unsupported": "Non riesco ancora a leggere questo tipo di messaggio. Invia un testo o una foto.",
        "voice_failed": "Non sono riuscito a capire il messaggio vocale. Invialo di nuovo o scrivi la tua domanda.",
        "download_failed": "Non sono riuscito a scaricare la foto. Inviala di nuovo.",
        "photo_only": "Foto inviata senza testo.",
        "some_failed": "(Impossibile scaricare {n} foto)",
        "too_many": "(Altre {n} foto escluse; il limite è {limit} per messaggio)",
    },
}


def media_text(key: str, message_text: str | None, org_locale: str | None, **params) -> str:
    locale = status_locale(message_text, org_locale)
    return (STRINGS.get(locale) or STRINGS["en"])[key].format(**params)
