"""Localize known messages of the day when the web renders them."""

from .i18n import current_language, translate
from .i18n_castellano_admin_aux import ES


_WELCOME = 'gks.admin.aux.setup.motd_welcome'
_BBS_NAME = 'gks.admin.aux.setup.motd_bbs'
_STOCK = (
    (_WELCOME, 'Welcome back to {bbs}!'),
    ('gks.admin.aux.setup.motd_doors', 'Did you know we have door games? Press G from the main menu.'),
    ('gks.admin.aux.setup.motd_bulletins', 'Bulletins keep you up to date — check Tools → Bulletins.'),
    ('gks.admin.aux.setup.motd_chat', 'Want to chat in real time? IRC and MRC are both available under Chat.'),
)
_GKS_NOTICES = {
    '¿Te apetece charlar? Entra en #gks desde el portal IRC o desde el menú Chat.':
        'Feel like chatting? Join #gks from the IRC portal or the Chat menu.',
    'Ponte al día con las novedades de GKS en Herramientas → Boletines.':
        'Catch up on GKS news under Tools → Bulletins.',
    '¿Has oído hablar de los juegos door? En el wiki de GKS contamos qué son y de dónde vienen las BBS.':
        'Heard of door games? The GKS wiki explains what they are and where BBSes came from.',
    '¡Te damos la bienvenida a GKS BBS! Si acabas de llegar, empieza por la guía del wiki.':
        'Welcome to GKS BBS! If you are new here, start with the guide on the wiki.',
}
_GKS_NOTICES_ES = {english: spanish for spanish, english in _GKS_NOTICES.items()}


def _stock_translation(key, english, bbs_name, language=None):
    if key == _WELCOME:
        bbs_name = bbs_name or translate(_BBS_NAME, 'the BBS', _language=language)
        return translate(key, english, _language=language, bbs=bbs_name)
    return translate(key, english, _language=language)


def setup_motds(bbs_name):
    """Keep the original setup wizard examples and their catalogue keys."""
    return [_stock_translation(key, english, bbs_name) for key, english in _STOCK]


def localize_motd(text, bbs_name):
    """Recognize exact shipped text in either language, leaving custom rows intact."""
    language = current_language()
    if language not in ('es', 'en'):
        return text
    for key, english in _STOCK:
        sources = (
            english.format(bbs=bbs_name or 'the BBS'),
            ES[key].format(bbs=bbs_name or ES[_BBS_NAME]),
        )
        if text in sources:
            return _stock_translation(key, english, bbs_name, language)
    notices = _GKS_NOTICES if language == 'en' else _GKS_NOTICES_ES
    return notices.get(text, text)
