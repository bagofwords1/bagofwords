"""What a chat user reads when a file could not be delivered to the chat.

The agent's answer may already say the file is attached, so silence would leave
the person waiting for it. Rendered server-side, so the strings live here
rather than in ``locales/*.json``, like ``teams_status_strings.py`` (whose
``status_locale`` picks the language).
"""
from __future__ import annotations

_NOT_DELIVERED = {
    "en": "I couldn't send {name} here. You can open it in the session:",
    "es": "No pude enviar {name} aquí. Puedes abrirlo en el informe:",
    "he": "לא הצלחתי לשלוח כאן את {name}. אפשר לפתוח אותו בשיחה:",
    "fr": "Je n'ai pas pu envoyer {name} ici. Vous pouvez l'ouvrir dans le rapport :",
    "sv": "Jag kunde inte skicka {name} här. Du kan öppna den i rapporten:",
    "ar": "تعذّر إرسال {name} هنا. يمكنك فتحه في التقرير:",
    "ru": "Не удалось отправить {name} сюда. Файл можно открыть в отчёте:",
    "de": "Ich konnte {name} hier nicht senden. Du kannst die Datei im Bericht öffnen:",
    "pt": "Não consegui enviar {name} aqui. Você pode abri-lo no relatório:",
    "it": "Non sono riuscito a inviare {name} qui. Puoi aprirlo nel report:",
}


def file_not_delivered_text(locale: str, name: str, url: str) -> str:
    template = _NOT_DELIVERED.get(locale) or _NOT_DELIVERED["en"]
    # The URL on its own line, bare, so the chat app links it.
    return f"{template.replace('{name}', name)}\n{url}"
