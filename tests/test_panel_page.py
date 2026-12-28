"""Шов: веб-панель — десктопная оболочка при сохранённой мобильной навигации."""
from bot.services.panel import PAGE


def test_desktop_shell_present():
    assert 'class="side"' in PAGE
    assert 'id="snav"' in PAGE
    assert 'id="nav"' in PAGE
    assert '@media (min-width:60rem)' in PAGE
    assert 'grid-template-columns:var(--side-w) minmax(0,1fr)' in PAGE
    assert 'max-width:var(--content-max)' in PAGE


def test_chat_has_two_pane_desktop_layout():
    assert 'function chatSideHtml()' in PAGE
    assert 'function chatPaneHtml()' in PAGE
    assert 'function drawChatLayout()' in PAGE
    assert "matchMedia('(min-width: 60rem)')" in PAGE
    assert 'grid-template-columns:minmax(240px,300px) minmax(0,1fr)' in PAGE


def test_page_avoids_horizontal_overflow_primitives():
    assert 'overflow-x:clip' in PAGE
    assert '100vw' not in PAGE
