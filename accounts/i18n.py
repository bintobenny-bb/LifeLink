from django.utils.translation import get_language

UI_TRANSLATIONS = {
    "en": {
        "nav_home": "Home",
        "nav_about": "About",
        "nav_how_it_works": "How It Works",
        "nav_contact": "Contact",
        "nav_dashboard": "Dashboard",
        "nav_login": "Login",
        "nav_register": "Create Account",
        "nav_logout": "Logout",
        "hero_tagline": "Connecting Donors, Saving Lives.",
        "language_label": "Language",
        "offline_title": "You are currently offline",
        "offline_message": (
            "Non-critical LifeLink pages remain viewable offline. Reconnect to "
            "submit blood requests, confirm donations, or view live inventory."
        ),
        "offline_retry": "Retry Connection",
    },
    "ml": {
        "nav_home": "ഹോം",
        "nav_about": "കുറിച്ച്",
        "nav_how_it_works": "പ്രവർത്തന രീതി",
        "nav_contact": "ബന്ധപ്പെടുക",
        "nav_dashboard": "ഡാഷ്ബോർഡ്",
        "nav_login": "ലോഗിൻ",
        "nav_register": "അക്കൗണ്ട് തുടങ്ങുക",
        "nav_logout": "ലോഗൗട്ട്",
        "hero_tagline": "ദാതാക്കളെ ബന്ധിപ്പിക്കുന്നു, ജീവൻ രക്ഷിക്കുന്നു.",
        "language_label": "ഭാഷ",
        "offline_title": "നിങ്ങൾ ഇപ്പോൾ ഓഫ്‌ലൈനാണ്",
        "offline_message": (
            "അത്യാവശ്യമല്ലാത്ത വിവരങ്ങൾ ഓഫ്‌ലൈനിൽ ലഭ്യമാണ്. രക്ത അഭ്യർത്ഥനകൾ സമർപ്പിക്കാനും "
            "തത്സമയ സ്റ്റോക്ക് പരിശോധിക്കാനും ഇന്റർനെറ്റ് കണക്ഷൻ പുനഃസ്ഥാപിക്കുക."
        ),
        "offline_retry": "വീണ്ടും ശ്രമിക്കുക",
    },
}


def bilingual_ui(request):
    """Expose active language code and English/Malayalam UI text dictionary."""
    lang = (get_language() or "en").split("-")[0].lower()
    if lang not in UI_TRANSLATIONS:
        lang = "en"
    return {
        "ll_lang": lang,
        "ll_text": UI_TRANSLATIONS[lang],
        "ll_languages": (
            ("en", "English"),
            ("ml", "മലയാളം"),
        ),
    }
