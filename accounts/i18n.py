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
        "portal_dashboard": "Dashboard",
        "portal_notifications": "Notifications",
        "portal_wallet": "Recognition Wallet",
        "portal_family_links": "Family Links",
        "portal_requests": "My Blood Requests",
        "portal_find_hospitals": "Find Hospitals",
        "portal_member_hub": "Member Hub",
        "portal_logout": "Logout",
        "helpline_title": "Offline Emergency Blood Helplines (India)",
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
        "portal_dashboard": "ഡാഷ്ബോർഡ്",
        "portal_notifications": "അറിയിപ്പുകൾ",
        "portal_wallet": "അംഗീകാര വാലറ്റ്",
        "portal_family_links": "കുടുംബ ബന്ധങ്ങൾ",
        "portal_requests": "രക്ത അഭ്യർത്ഥനകൾ",
        "portal_find_hospitals": "ആശുപത്രികൾ കണ്ടെത്തുക",
        "portal_member_hub": "മെമ്പർ ഹബ്",
        "portal_logout": "ലോഗൗട്ട്",
        "helpline_title": "ഓഫ്‌ലൈൻ അടിയന്തര രക്ത ഹെൽപ്പ്‌ലൈനുകൾ",
    },
}

NOTIFICATION_TEMPLATES = {
    "en": {
        "emergency_alert": "Emergency Blood Alert from {hospital}: {units} unit(s) of {blood_group} needed.",
        "appointment_reminder": "Reminder: Your blood donation appointment at {hospital} is on {date}.",
    },
    "ml": {
        "emergency_alert": "{hospital} ആശുപത്രിയിൽ നിന്നും അടിയന്തര അറിയിപ്പ്: {blood_group} ({units} യൂണിറ്റ്) ആവശ്യമുണ്ട്.",
        "appointment_reminder": "ഓർമ്മപ്പെടുത്തൽ: {hospital} ആശുപത്രിയിലെ നിങ്ങളുടെ രക്തദാന അപ്പോയിന്റ്മെന്റ് {date} തീയതിയിലാണ്.",
    },
}


def get_localized_notification_text(key, lang="en", **kwargs):
    """Render a localized notification string in English or Malayalam."""
    code = (lang or "en").split("-")[0].lower()
    catalog = NOTIFICATION_TEMPLATES.get(code, NOTIFICATION_TEMPLATES["en"])
    template = catalog.get(key) or NOTIFICATION_TEMPLATES["en"].get(key, "")
    return template.format(**kwargs)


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
