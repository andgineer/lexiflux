# Lexiflux Calibre Plugin

This directory contains the Calibre plugin source files for Lexiflux integration.

## File Structure

- `__init__.py` - Plugin metadata and configuration
- `ui.py` - Main plugin UI implementation with upload functionality
- `config.py` - Configuration dialog for plugin settings
- `plugin-import-name-lexiflux.txt` - Empty file required for multi-file plugins
- `images/icon.png` - Plugin icon (optional, 48x48 pixels recommended)

## Building the Plugin

Downloading the plugin from Lexiflux pairs it with that server and account. Installing a newly downloaded ZIP applies its server URL and token together. Changes made in Calibre's plugin preferences persist until the next personalized installation.

## Development

To test the plugin during development:

1. Create a ZIP file containing all files in this directory
2. Load the ZIP file in Calibre via Preferences → Plugins → Load plugin from file
3. Restart Calibre

## Features

- Send one or more selected books directly, preferring EPUB, HTML, then TXT
- Convert other supported Calibre formats to a temporary EPUB with a single confirmation per batch
- Track progress, cancel, and retry remaining books with per-book error details
- Open a single imported book in the Lexiflux reader
- Metadata preservation during upload
- Configuration dialog with connection testing
- Keyboard shortcut support (Ctrl+Shift+L)

## Server Integration

The plugin sends books to the `/calibre/upload/` endpoint using multipart form data with:
- `book_file` - The book file content
- `metadata` - JSON metadata including title, authors, language, etc.

## From a Library search

In **Library → Ask Library**, select **Show in Calibre**. Verify the selected title,
then click **Send to Lexiflux** in the desktop toolbar. Confirm conversion if prompted.
Return to the browser and choose **Refresh results** if the card has not updated.
**Find manually** supplies the library, title, author and numeric ID if the browser
cannot launch the desktop app or the library name is ambiguous.

Version 1.2.0 adds optional `library_uuid` and `book_uuid` fields to the upload metadata.
When both IDs match, refresh shows **Open in Lexiflux** even before indexing finishes.
Older plugins can still send books. Lexiflux recognizes those copies only when both
sides have identical indexed text in the same language. If conversion changes the
text or an index is missing, open the import from **Books**. Similar titles never
trigger a merge. The existing API token still authenticates every upload.
