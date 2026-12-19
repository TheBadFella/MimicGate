from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from patchright.async_api import Error, async_playwright

from src.chatgpt.errors import PromptAttachmentFallbackError
from src.gemini.client import GeminiClient


class GeminiAttachmentTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        playwright = await self.enterAsyncContext(async_playwright())
        chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        options = {"executable_path": str(chrome)} if chrome.exists() else {}
        try:
            browser = await playwright.chromium.launch(**options)
        except Error as exc:
            self.skipTest(f"browser runtime is not available: {exc}")
        self.addAsyncCleanup(browser.close)
        self.page = await browser.new_page()
        self.client = GeminiClient(self.page)
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.files = [directory / "image.png", directory / "notes.txt"]
        for path in self.files:
            path.write_bytes(b"test attachment")

    async def load_composer(self, *, mapped: bool, preview_limit: int = 2, existing_preview: bool = False) -> None:
        await self.page.set_content("""
            <div id="history"></div>
            <input type="file" class="hidden-file-input" id="inert" multiple hidden>
            <input-area-v2 style="display:block">
                <rich-textarea><div class="ql-editor textarea" contenteditable="true"></div></rich-textarea>
                <uploader style="display:block;padding:1px">
                    <images-files-uploader style="display:block;padding:1px">
                        <div class="file-preview-container attachment-container" style="min-height:1px"></div>
                    </images-files-uploader>
                </uploader>
                <button aria-label="Upload &amp; tools">Attach</button>
                <div id="menu" hidden></div>
                <button aria-label="Send message">Send</button>
            </input-area-v2>
        """)
        await self.page.evaluate("""({mapped, previewLimit, existingPreview}) => {
            const tray = document.querySelector('.file-preview-container');
            const menu = document.querySelector('#menu');
            const upload = document.createElement(mapped ? 'gem-menu-item' : 'button');
            upload.setAttribute('role', 'menuitem');
            upload.setAttribute('aria-label', 'Upload files. Documents, data, code files');
            upload.textContent = 'Upload files';
            menu.append(upload);
            const addPreview = (container, name) => {
                const chip = document.createElement('uploader-file-preview');
                chip.innerHTML = '<div class="file-preview-chip"><button aria-label="Remove file"></button></div>';
                chip.querySelector('button').textContent = name;
                container.append(chip);
            };
            const wireInput = input => input.addEventListener('change', () => {
                for (const file of Array.from(input.files).slice(0, previewLimit)) {
                    addPreview(tray, file.name);
                }
            });
            const input = document.querySelector('#inert');
            if (mapped) {
                addPreview(document.querySelector('#history'), 'previous-turn.txt');
                input.addEventListener('change', () => window.inertInputUsed = true);
            } else {
                wireInput(input);
            }
            if (existingPreview) addPreview(tray, 'existing-draft.txt');
            document.querySelector('[aria-label="Upload & tools"]').onclick = () => menu.hidden = false;
            upload.onclick = () => {
                menu.hidden = true;
                const active = mapped ? document.createElement('input') : input;
                if (mapped) {
                    active.type = 'file';
                    active.multiple = true;
                    active.hidden = true;
                    wireInput(active);
                    menu.after(active);
                }
                active.click();
            };
            document.addEventListener('keydown', event => {
                if (event.key === 'Escape') menu.hidden = true;
            });
            document.querySelector('[aria-label="Send message"]').onclick = () => {
                window.sentFiles = Array.from(tray.querySelectorAll('button'), chip => chip.textContent);
            };
        }""", {"mapped": mapped, "previewLimit": preview_limit, "existingPreview": existing_preview})

    async def load_current_composer(self) -> None:
        """Current markup: Lexical-style contenteditable, attachment tiles with upload progress."""
        await self.page.set_content("""
            <form>
                <ul aria-label="Attached files"></ul>
                <div contenteditable="true" role="textbox" aria-label="Ask Gemini" data-test-id="prompt-input"><p><br></p></div>
                <button type="button" aria-label="Open input menu to select tools and upload types">+</button>
                <div id="menu" role="menu" hidden>
                    <div role="menuitem" aria-label="Upload files. Documents, data, code files">Upload files</div>
                </div>
                <button type="button" aria-label="Send message" data-test-id="send-button">Send</button>
            </form>
        """)
        await self.page.evaluate("""() => {
            const tray = document.querySelector('ul');
            const menu = document.querySelector('#menu');
            document.querySelector('[aria-label^="Open input menu"]').onclick = () => menu.hidden = false;
            menu.querySelector('[role=menuitem]').onclick = () => {
                menu.hidden = true;
                const input = document.createElement('input');
                input.type = 'file';
                input.multiple = true;
                input.hidden = true;
                input.addEventListener('change', () => {
                    for (const file of input.files) {
                        const tile = document.createElement('li');
                        tile.innerHTML = '<div data-test-id="attachment-tile"><span></span>' +
                            '<div role="progressbar" aria-label="Uploading"></div></div>';
                        tile.querySelector('span').textContent = file.name;
                        tray.append(tile);
                        setTimeout(() => tile.querySelector('[role=progressbar]').remove(), 1500);
                    }
                });
                menu.after(input);
                input.click();
            };
            document.querySelector('[data-test-id=send-button]').onclick = () => {
                if (document.querySelector('[role=progressbar]')) return;
                window.sentFiles = Array.from(tray.querySelectorAll('span'), span => span.textContent);
                window.sentText = document.querySelector('[data-test-id=prompt-input]').innerText;
            };
        }""")

    async def test_current_composer_types_and_waits_for_tile_uploads(self) -> None:
        await self.load_current_composer()
        await self.send_attachments()
        self.assertEqual(await self.page.evaluate("window.sentFiles"), ["image.png", "notes.txt"])
        self.assertEqual((await self.page.evaluate("window.sentText")).strip(), "Use both attachments")

    async def send_attachments(self) -> None:
        with (
            patch("src.gemini.client.random_delay", new_callable=AsyncMock),
            patch("src.gemini.client.wait_for_response_complete", new=AsyncMock(return_value=True)),
            patch("src.gemini.client.extract_last_response_via_copy", new=AsyncMock(return_value="Done")),
        ):
            await self.client.send_message(
                "Use both attachments",
                image_paths=[str(self.files[0])],
                file_paths=[str(self.files[1])],
            )

    async def test_mapped_thread_upload_uses_chooser_instead_of_inert_input(self) -> None:
        await self.load_composer(mapped=True)
        await self.send_attachments()
        self.assertEqual(await self.page.evaluate("window.sentFiles"), ["image.png", "notes.txt"])
        self.assertFalse(await self.page.evaluate("Boolean(window.inertInputUsed)"))
        self.assertFalse(await self.page.locator("#menu").is_visible())

    async def test_new_chat_sends_both_attachments(self) -> None:
        await self.load_composer(mapped=False)
        await self.send_attachments()
        self.assertEqual(await self.page.evaluate("window.sentFiles"), ["image.png", "notes.txt"])

    async def test_wrappers_and_partial_batch_cannot_enable_send(self) -> None:
        wait_until_ready = self.client._wait_for_attachments_ready

        async def wait_briefly(minimum_previews: int) -> None:
            await wait_until_ready(minimum_previews, timeout_s=0.3)

        for preview_limit in (0, 1):
            with self.subTest(preview_limit=preview_limit):
                await self.load_composer(mapped=False, preview_limit=preview_limit, existing_preview=preview_limit == 1)
                with patch.object(self.client, "_wait_for_attachments_ready", side_effect=wait_briefly):
                    with self.assertRaisesRegex(PromptAttachmentFallbackError, "preview"):
                        await self.send_attachments()
                self.assertIsNone(await self.page.evaluate("window.sentFiles"))

    async def test_missing_upload_menu_item_closes_overlay_without_sending(self) -> None:
        await self.load_composer(mapped=True)
        await self.page.locator("#menu [role='menuitem']").evaluate("item => item.remove()")
        with self.assertRaises(PromptAttachmentFallbackError):
            await self.send_attachments()
        self.assertFalse(await self.page.locator("#menu").is_visible())
        self.assertIsNone(await self.page.evaluate("window.sentFiles"))
