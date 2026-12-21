import unittest

from main import app


class RouteTests(unittest.TestCase):
    def setUp(self):
        self.client = app.test_client()

    def test_home_links_to_settings(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="settings-toggle"', response.data)
        self.assertIn(b'id="settings-popover"', response.data)
        self.assertIn(b'id="character-form"', response.data)
        self.assertIn(b'id="character-step"', response.data)
        self.assertIn(b'id="character-name"', response.data)
        self.assertIn(b'Name <span>(optional)</span>', response.data)
        self.assertIn(b'placeholder="Abenteurer 1"', response.data)
        self.assertIn(b'Abenteurer 1', response.data)
        self.assertIn(b'id="characters-complete"', response.data)
        self.assertIn(b'id="generate-animation"', response.data)
        self.assertIn(b'id="story-animation"', response.data)
        self.assertIn(b'id="character-prompt"', response.data)
        self.assertIn(b'id="character-list"', response.data)

    def test_settings_page_and_script_are_available(self):
        response = self.client.get("/settings")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'<meta name="backend-url"', response.data)
        for field in (
            b'basePrompt',
            b'negativePrompt',
            b'id="settings-form"',
        ):
            self.assertIn(field, response.data)
        for removed_setting in (
            b'id="storage-usage"',
            b'id="export-workspace"',
            b'id="import-workspace"',
            b'id="clear-assets"',
            b'Lokale Daten',
            b'id="backend-url"',
            b'id="test-connection"',
            b'Backend-Verbindung',
        ):
            self.assertNotIn(removed_setting, response.data)
        script = self.client.get("/static/settings.js")
        self.assertEqual(script.status_code, 200)
        script.close()
        generator = self.client.get("/static/generator.js")
        self.assertEqual(generator.status_code, 200)
        self.assertIn(b'"Abenteurer 1"', generator.data)
        self.assertIn(b'"Abenteurer 4"', generator.data)
        generator.close()


if __name__ == "__main__":
    unittest.main()
