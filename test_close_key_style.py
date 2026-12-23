import unittest

import i18n
import voice


class CloseKeyStyleTests(unittest.TestCase):
    def test_close_symbol_uses_the_same_key_style_as_escape(self):
        self.addCleanup(i18n.set_language, 'de')
        for language in ('en', 'de'):
            with self.subTest(language=language):
                i18n.set_language(language)
                text = i18n.t('window.closes')
                detail = voice.KeyText(text, 'voice-detail')
                keys = []

                def collect(widget):
                    if widget.has_css_class('voice-key') and widget.get_opacity() > 0:
                        keys.append(widget.get_text())
                    child = widget.get_first_child()
                    while child is not None:
                        collect(child)
                        child = child.get_next_sibling()

                collect(detail)
                self.assertEqual(keys, ['Esc', '×'])
                self.assertEqual(detail.get_text(), text)
