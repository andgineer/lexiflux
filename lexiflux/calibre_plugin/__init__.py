"""Calibre plugin for Lexiflux integration."""

from hashlib import sha256

from calibre.customize import InterfaceActionBase
from calibre.utils.config import JSONConfig


class LexifluxPlugin(InterfaceActionBase):
    """Main plugin class for Calibre integration."""

    name = "Send to Lexiflux"
    description = "Send books to Lexiflux server"
    supported_platforms = ["windows", "osx", "linux"]
    author = "Lexiflux"
    version = (1, 1, 1)
    minimum_calibre_version = (0, 7, 53)

    # Points to the actual UI implementation
    actual_plugin = "calibre_plugins.lexiflux.ui:InterfacePlugin"
    
    # Placeholder replaced in plugin download - do not change even formatting (see constants.py)
    default_prefs = {
        'server_url': 'https://your-lexiflux-server.com',
        'api_token': '',
    }

    @classmethod
    def connection_settings(cls):
        prefs = JSONConfig("plugins/lexiflux")
        prefs.defaults.update(cls.default_prefs)
        token = cls.default_prefs["api_token"]
        if token:
            # Each personalized download issues a new token for its server.
            # Apply that pair once so later manual edits survive Calibre restarts.
            fingerprint = sha256(token.encode()).hexdigest()
            if prefs.get("installed_token_fingerprint") != fingerprint:
                with prefs:
                    prefs["server_url"] = cls.default_prefs["server_url"]
                    prefs["api_token"] = token
                    prefs["installed_token_fingerprint"] = fingerprint
        return prefs

    def is_customizable(self):
        """Plugin has configuration dialog."""
        return True

    def config_widget(self):
        """Return configuration widget."""
        from calibre_plugins.lexiflux.config import ConfigWidget

        return ConfigWidget()

    def save_settings(self, config_widget):
        """Save configuration settings."""
        config_widget.save_settings()

        # Apply settings to running plugin instance
        ac = self.actual_plugin_
        if ac is not None:
            ac.apply_settings()
