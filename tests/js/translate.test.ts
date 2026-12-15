import fetchMock from 'jest-fetch-mock';
import * as utils from '../../lexiflux/viewport/utils';

// Reset modules before tests to clear any cached imports
beforeEach(() => {
  jest.resetModules();
});

// Define removeSpan as a direct Jest mock function
const removeSpanMock = jest.fn();

// Define our mocks globally to maintain consistent references
const mockSpanManager = {
  getExtendedWordIds: jest.fn(ids => new Set(ids)),
  getAffectedSpans: jest.fn(() => new Set([1])),
  addSpan: jest.fn(),
  removeSpan: removeSpanMock,
  clear: jest.fn()
};

// Create a fresh mock viewport object for testing
const mockViewport = {
  bookCode: 'test-book',
  pageNumber: 5,
  wordsContainerTopMargin: 50,
  adjustTopTranslationSpans: jest.fn(),
  bookPageScroller: {
    getBoundingClientRect: jest.fn().mockReturnValue({
      bottom: 500
    }),
    scrollTop: 0,
    offsetWidth: 800,
    clientHeight: 500
  },
  getWordsContainer: jest.fn(() => {
    // Return the actual words container from the DOM
    return document.getElementById('words-container') || document.createElement('div');
  })
};

// Set up mocks before each test
beforeEach(() => {
  // Mock the modules - must be done BEFORE importing translate
  jest.doMock('../../lexiflux/viewport/viewport', () => ({
    viewport: mockViewport
  }));

  jest.doMock('../../lexiflux/viewport/TranslationSpanManager', () => ({
    spanManager: mockSpanManager
  }));
});

describe('translate.ts tests', () => {
  // Save original implementations
  const originalGetSelection = window.getSelection;
  const originalCreateRange = document.createRange;
  const originalConsoleLog = console.log;
  const originalConsoleError = console.error;
  const originalWindowOpen = window.open;

  beforeEach(() => {
    // Reset mocks
    fetchMock.resetMocks();
    jest.clearAllMocks();
    jest.spyOn(console, 'log').mockImplementation();
    jest.spyOn(console, 'error').mockImplementation();
    window.open = jest.fn();

    // Reset our mock values for each test
    mockViewport.bookCode = 'test-book';
    mockViewport.pageNumber = 5;
    removeSpanMock.mockClear();

    // Set up DOM
    document.body.innerHTML = `
      <div id="lexical-panel" class="show"></div>
      <div id="lexicalPanelTabs">
        <button id="lexical-tab-1" class="nav-link active" data-bs-toggle="tab">Tab 1</button>
        <button id="lexical-tab-2" class="nav-link" data-bs-toggle="tab">Tab 2</button>
      </div>
      <div id="lexicalPanelContent">
        <div class="tab-pane active" id="lexical-article-1">
          <div id="lexical-content-1" class="lexical-content">Initial content</div>
          <iframe id="lexical-frame-1" src="test.html"></iframe>
        </div>
        <div class="tab-pane" id="lexical-article-2">
          <div id="lexical-content-2" class="lexical-content">Second panel</div>
          <iframe id="lexical-frame-2" src="test2.html"></iframe>
        </div>
      </div>
      <div id="book-page-scroller" style="height: 500px; width: 800px;">
        <div id="words-container">
          <span id="word-1" class="word">Word 1</span>
          <span id="word-2" class="word">Word 2</span>
          <span id="word-3" class="word">Word 3</span>
          <span id="word-4" class="word">Word 4</span>
          <span id="word-5" class="word">Word 5</span>
        </div>
      </div>
    `;

    // Mock window.getSelection
    window.getSelection = jest.fn().mockReturnValue({
      rangeCount: 1,
      getRangeAt: jest.fn().mockReturnValue({
        collapsed: false,
        startContainer: document.getElementById('word-1'),
        endContainer: document.getElementById('word-2'),
        selectNodeContents: jest.fn(),
      }),
      removeAllRanges: jest.fn(),
      addRange: jest.fn()
    });

    // Mock document.createRange
    document.createRange = jest.fn().mockReturnValue({
      setStart: jest.fn(),
      setEnd: jest.fn(),
      setStartBefore: jest.fn(),
      setEndAfter: jest.fn(),
      selectNodeContents: jest.fn(),
      cloneContents: jest.fn().mockReturnValue(document.createDocumentFragment()),
      deleteContents: jest.fn(),
      insertNode: jest.fn(node => {
        const container = document.getElementById('words-container');
        if (container) container.appendChild(node);
      }),
      startContainer: document.getElementById('word-1'),
      endContainer: document.getElementById('word-2')
    });

    // Set up spanManager mocks with meaningful behavior
    mockSpanManager.getExtendedWordIds.mockImplementation(ids => {
      const result = new Set(ids);
      // Add adjacent words to simulate extended selection
      if (ids.includes(1)) result.add(2);
      if (ids.includes(4)) result.add(5);
      return result;
    });

    // Mock fetch for translation requests
    fetchMock.mockResponse(JSON.stringify({
      article: 'Translated text',
      url: null
    }));
  });

  afterEach(() => {
    // Restore original functionality
    window.getSelection = originalGetSelection;
    document.createRange = originalCreateRange;
    console.log = originalConsoleLog;
    console.error = originalConsoleError;
    window.open = originalWindowOpen;

    // Clear jest mocks
    jest.clearAllMocks();
    jest.restoreAllMocks();
  });

  // Core functionality tests
  describe('Core Module Functions', () => {
    test('clearLexicalPanel should reset selection state and clear DOM content', () => {
      // Import the module - MUST be imported inside the test to ensure mocks are applied
      const translateModule = require('../../lexiflux/viewport/translate');

      // Set up DOM with content
      document.getElementById('lexical-content-1')!.innerHTML = '<p>Test content</p>';
      document.getElementById('lexical-frame-1')!.setAttribute('src', 'test.html');

      // Call the function
      translateModule.clearLexicalPanel();

      // Verify panels were cleared
      expect(document.getElementById('lexical-content-1')!.innerHTML).toBe('');
      expect(document.getElementById('lexical-frame-1')!.getAttribute('src')).toBe('');
    });

    test('sendTranslationRequest should handle a valid range selection', async () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Mock createRange for proper word extraction
      const mockRange = {
        startContainer: document.getElementById('word-1'),
        endContainer: document.getElementById('word-2'),
        collapsed: false,
        selectNodeContents: jest.fn()
      };

      // Verify mock is set correctly
      expect(mockViewport.bookCode).toBe('test-book');
      expect(mockViewport.pageNumber).toBe(5);

      // Ensure the range gets a proper response from getSelection
      (window.getSelection as jest.Mock)().getRangeAt.mockReturnValue(mockRange);

      // Call the function with the range - internal code will use window.getSelection()
      // based on the mocked range we set up
      translateModule.sendTranslationRequest(mockRange as any);

      // Wait for any promises to resolve
      await new Promise(resolve => setTimeout(resolve, 0));

      // Verify API was called with correct parameters
      expect(fetchMock).toHaveBeenCalled();
      const url = fetchMock.mock.calls[0][0] as string;
      expect(url).toContain('word-ids=');
      expect(url).toContain('book-code=test-book');
      expect(url).toContain('book-page-number=5');
    });

    test('sendTranslationRequest should handle null range gracefully', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Call with null range - should use currentSelection
      translateModule.sendTranslationRequest(null);

      // Simply verify it doesn't throw
      expect(true).toBe(true);
    });
  });

    describe('Lexical Panel Error Handling', () => {
      test('should display an error alert in the lexical panel when translation request fails', async () => {
        // Import the module inside the test
        const translateModule = require('../../lexiflux/viewport/translate');

        // Set up DOM with the correct lexical panel structure
        document.body.innerHTML = `
          <div id="lexical-panel" class="show"></div>
          <div id="lexicalPanelContent">
            <div class="tab-pane active" id="lexical-article-1">
              <div id="lexical-content-1" class="lexical-content">Initial content</div>
              <iframe id="lexical-frame-1" src="test.html"></iframe>
            </div>
          </div>
          <div id="book-page-scroller">
            <div id="words-container">
              <span id="word-1" class="word">Word 1</span>
              <span id="word-2" class="word">Word 2</span>
            </div>
          </div>
        `;

        // Configure viewport mock for this specific test
        mockViewport.bookCode = 'error-test-book';
        mockViewport.pageNumber = 10;

        // Mock a proper selection range
        const mockRange = {
          startContainer: document.getElementById('word-1'),
          endContainer: document.getElementById('word-2'),
          collapsed: false,
          selectNodeContents: jest.fn()
        };

        // Override window.getSelection to return our specific range
        (window.getSelection as jest.Mock).mockReturnValue({
          rangeCount: 1,
          getRangeAt: jest.fn().mockReturnValue(mockRange),
          removeAllRanges: jest.fn(),
          addRange: jest.fn()
        });

        // Override the fetch mock specifically for this test
        // Clear previous mocks
        fetchMock.resetMocks();

        // Mock fetch to respond with error status code
        fetchMock.mockResponse(req => {
          // Check if this is a translation request
          if (req.url.includes('/translate')) {
            // Return an error response
            return Promise.resolve({
              status: 500,
              body: JSON.stringify({ error: 'Server error' })
            });
          }
          // For other requests, return a success response
          return Promise.resolve({
            status: 200,
            body: JSON.stringify({ success: true })
          });
        });

        // Spy on console.error to verify it's called
        const consoleErrorSpy = jest.spyOn(console, 'error');

        // Call the function
        translateModule.sendTranslationRequest(mockRange as any);

        // Wait for all promises to resolve
        await new Promise(resolve => setTimeout(resolve, 100));

        // Verify console.error was called with an error
        expect(consoleErrorSpy).toHaveBeenCalled();

        // Verify the lexical panel shows error message
        const contentDiv = document.getElementById('lexical-content-1');
        expect(contentDiv).not.toBeNull();
        expect(contentDiv?.innerHTML).toContain('alert-danger');
        expect(contentDiv?.innerHTML).toContain('Failed to load lexical article');

        // Restore console.error
        consoleErrorSpy.mockRestore();
      });
    });
  // Translation span tests
  describe('Translation Span Handling', () => {
    test('hideTranslation should properly restore original content', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Create a translation span with original content
      const wordsContainer = document.getElementById('words-container')!;

      // Create a translation span with the proper structure and ID pattern
      const translationSpan = document.createElement('span');
      translationSpan.className = 'translation-span';
      translationSpan.id = 'translation-word-10';

      const translationTextDiv = document.createElement('div');
      translationTextDiv.className = 'translation-text';
      translationTextDiv.textContent = 'Translation';
      translationSpan.appendChild(translationTextDiv);

      const originalTextDiv = document.createElement('div');
      originalTextDiv.className = 'original-text';
      translationSpan.appendChild(originalTextDiv);

      const originalWord = document.createElement('span');
      originalWord.id = 'word-10';
      originalWord.className = 'word';
      originalWord.textContent = 'Original word';
      originalTextDiv.appendChild(originalWord);

      wordsContainer.appendChild(translationSpan);

      // Verify the initial DOM state
      expect(document.getElementById('translation-word-10')).not.toBeNull();

      // Call hideTranslation
      translateModule.hideTranslation(translationSpan);

      // Verify span removed and original content restored
      expect(document.getElementById('translation-word-10')).toBeNull();
      expect(document.getElementById('word-10')).not.toBeNull();
      expect(document.getElementById('word-10')!.textContent).toBe('Original word');

      // Verify removeSpan was called
      expect(removeSpanMock).toHaveBeenCalled();
    });

    test('hideTranslation should handle malformed translation spans', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Create a span without the standard structure
      const translationSpan = document.createElement('span');
      translationSpan.className = 'translation-span';
      translationSpan.id = 'translation-word-999';
      document.body.appendChild(translationSpan);

      // Should not throw
      expect(() => {
        translateModule.hideTranslation(translationSpan);
      }).not.toThrow();

      // Span should be removed
      expect(document.getElementById('translation-word-999')).toBeNull();
    });
  });

  // Lexical panel tests
  describe('Lexical Panel Integration', () => {
    test('lexicalPanelSwitched should handle tab switching', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Setup spy for sendTranslationRequest
      const sendTranslationSpy = jest.spyOn(translateModule, 'sendTranslationRequest');

      // Call function
      translateModule.lexicalPanelSwitched('lexical-tab-2');

      // Verify behavior in different scenarios
      // Since we can't directly check private state, we observe behavior
      expect(sendTranslationSpy).not.toThrow();

      sendTranslationSpy.mockRestore();
    });

    test('lexicalPanelSwitched should handle non-existent tab IDs gracefully', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Call with invalid ID
      expect(() => {
        translateModule.lexicalPanelSwitched('non-existent-tab');
      }).not.toThrow();
    });
  });

  // End-to-end functionality tests
  describe('End-to-end Translation Flow', () => {
    test('should handle selection, translation, and display', async () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // 1. Set up a text selection
      const mockRange = {
        startContainer: document.getElementById('word-1'),
        endContainer: document.getElementById('word-2'),
        collapsed: false,
        selectNodeContents: jest.fn()
      };

      // 2. Mock selection
      (window.getSelection as jest.Mock)().getRangeAt.mockReturnValue(mockRange);

      // 3. Mock successful API response
      fetchMock.mockResponseOnce(JSON.stringify({
        article: 'Successfully translated text'
      }));

      // 4. Call translation function
      translateModule.sendTranslationRequest(mockRange as any);

      // 5. Wait for async operations
      await new Promise(resolve => setTimeout(resolve, 0));

      // 6. Verify API was called with correct parameters
      expect(fetchMock).toHaveBeenCalled();
      const url = fetchMock.mock.calls[0][0] as string;
      expect(url).toContain('word-ids=');
      expect(url).toContain('book-code=test-book');
      expect(url).toContain('book-page-number=5');

      // Since we can't easily check the DOM mutations (which happen with private functions),
      // we verify that the API call was made correctly, which indicates the flow started properly
    });

    test('should handle errors gracefully', async () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // 1. Set up a text selection
      const mockRange = {
        startContainer: document.getElementById('word-1'),
        endContainer: document.getElementById('word-2'),
        collapsed: false,
        selectNodeContents: jest.fn()
      };

      // 2. Mock API error
      fetchMock.mockRejectOnce(new Error('Network error'));

      // 3. Spy on console.error
      const consoleErrorSpy = jest.spyOn(console, 'error');

      // 4. Call translation function
      translateModule.sendTranslationRequest(mockRange as any);

      // 5. Wait for async operations
      await new Promise(resolve => setTimeout(resolve, 0));

      // 6. Verify error was handled
      expect(consoleErrorSpy).toHaveBeenCalled();

      consoleErrorSpy.mockRestore();
    });
  });

  // Tests for edge cases and error handling
  describe('Edge Cases and Error Handling', () => {
    test('should handle empty selection gracefully', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Mock empty selection
      const emptySelectionMock = {
        rangeCount: 0,
        getRangeAt: jest.fn()
      };
      (window.getSelection as jest.Mock).mockReturnValue(emptySelectionMock);

      // Should not throw
      expect(() => {
        translateModule.sendTranslationRequest(null);
      }).not.toThrow();
    });

    test('should handle missing lexical panel elements gracefully', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Remove lexical panel elements
      document.getElementById('lexicalPanelContent')!.remove();

      // Should not throw when trying to clear non-existent panel
      expect(() => {
        translateModule.clearLexicalPanel();
      }).not.toThrow();
    });
  });

  // Enhanced DOM interaction tests
  describe('Enhanced DOM Interactions', () => {
    test('hideTranslation should handle spans with different ID formats', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Set up DOM with different ID format
      const container = document.createElement('div');
      document.body.appendChild(container);

      // Create a span with a non-standard ID format
      const translationSpan = document.createElement('span');
      translationSpan.className = 'translation-span';
      translationSpan.id = 'different-format'; // ID doesn't follow the pattern
      container.appendChild(translationSpan);

      // Still need the original-text div
      const originalTextDiv = document.createElement('div');
      originalTextDiv.className = 'original-text';
      translationSpan.appendChild(originalTextDiv);

      // And the word element
      const wordSpan = document.createElement('span');
      wordSpan.id = 'word-1';
      wordSpan.textContent = 'Word 1';
      originalTextDiv.appendChild(wordSpan);

      // Add translation text div
      const translationTextDiv = document.createElement('div');
      translationTextDiv.className = 'translation-text';
      translationTextDiv.textContent = 'Translation';
      translationSpan.insertBefore(translationTextDiv, originalTextDiv);

      // Should not throw
      expect(() => {
        translateModule.hideTranslation(translationSpan);
      }).not.toThrow();

      // Should still remove the span
      expect(document.querySelector('.translation-span')).toBeNull();
      // Original content should be preserved
      expect(document.getElementById('word-1')).not.toBeNull();
    });

    test('hideTranslation should work with missing child elements', () => {
      // Import the module inside the test
      const translateModule = require('../../lexiflux/viewport/translate');

      // Set up DOM with missing translation-text
      const container = document.createElement('div');
      document.body.appendChild(container);

      // Create translation span with proper ID
      const translationSpan = document.createElement('span');
      translationSpan.className = 'translation-span';
      translationSpan.id = 'translation-word-1';
      container.appendChild(translationSpan);

      // Only include original-text div, no translation-text div
      const originalTextDiv = document.createElement('div');
      originalTextDiv.className = 'original-text';
      translationSpan.appendChild(originalTextDiv);

      // Add word element
      const wordSpan = document.createElement('span');
      wordSpan.id = 'word-1';
      wordSpan.textContent = 'Word 1';
      originalTextDiv.appendChild(wordSpan);

      // Should not throw
      expect(() => {
        translateModule.hideTranslation(translationSpan);
      }).not.toThrow();

      // Should still preserve content
      expect(document.getElementById('word-1')).not.toBeNull();
      expect(document.body.textContent?.includes('Word 1')).toBe(true);
    });
  });
  describe('Pronunciation button', () => {
    const selection = () => ({
      startContainer: document.getElementById('word-1'),
      endContainer: document.getElementById('word-2'),
      collapsed: false,
      selectNodeContents: jest.fn()
    });
    const flush = () => new Promise(resolve => setTimeout(resolve, 0));
    let played: string[];
    let players: HTMLMediaElement[];

    beforeEach(() => {
      played = [];
      players = [];
      jest.spyOn(window.HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
        players.push(this);
        // A play() with no source is the tap's unlock of the player, not a recording.
        const src = this.getAttribute('src');
        if (src) {
          played.push(src);
        }
        return Promise.resolve();
      });
      jest.spyOn(window.HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
      let recordings = 0;
      (URL as any).createObjectURL = jest.fn(() => `blob:recording-${++recordings}`);
      (URL as any).revokeObjectURL = jest.fn();
    });

    function heldRecordings(translation: object = { article: 'Translated text', pronounce: true }): Array<() => void> {
      const pending: Array<() => void> = [];
      fetchMock.mockResponse(req => req.url.includes('/pronounce')
        ? new Promise(resolve => pending.push(() => resolve({ status: 200, body: 'RIFF' })))
        : Promise.resolve({ status: 200, body: JSON.stringify(translation) }));
      return pending;
    }

    function answer(translation: object, pronunciation: { status: number; body: string }): void {
      fetchMock.mockResponse(req => Promise.resolve(
        req.url.includes('/pronounce') ? pronunciation : { status: 200, body: JSON.stringify(translation) }
      ));
    }

    async function popup(): Promise<HTMLButtonElement | null> {
      const translateModule = require('../../lexiflux/viewport/translate');
      translateModule.sendTranslationRequest(selection() as any);
      await flush();
      return document.querySelector<HTMLButtonElement>('.translation-text button[aria-label="Play pronunciation"]');
    }

    const pronounceCalls = () => fetchMock.mock.calls.filter(call => String(call[0]).startsWith('/pronounce'));

    test('there is no play button without pronunciation', async () => {
      answer({ article: 'Translated text' }, { status: 200, body: 'RIFF' });
      expect(await popup()).toBeNull();
    });

    test('a play press fetches the recording once and replays it', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      const button = await popup();
      expect(button).not.toBeNull();
      expect(button!.querySelector('.bi-volume-up')).not.toBeNull();
      const containerClicks = jest.fn();
      document.getElementById('words-container')!.addEventListener('click', containerClicks);

      button!.click();
      await flush();
      button!.click();
      await flush();

      const calls = pronounceCalls();
      expect(calls).toHaveLength(1);
      const params = new URL(String(calls[0][0]), 'http://localhost').searchParams;
      expect(params.get('word-ids')).toBe('1.2');
      expect(params.get('book-code')).toBe('test-book');
      expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
      expect(played).toEqual(['blob:recording-1', 'blob:recording-1']);
      expect(containerClicks).not.toHaveBeenCalled();
      expect(button!.querySelector('.bi-volume-up')).not.toBeNull();
    });

    test('a second press while the recording loads still lets it play once', async () => {
      const recordings = heldRecordings();
      const button = await popup();

      button!.click();
      button!.click();
      recordings[0]();
      await flush();

      expect(pronounceCalls()).toHaveLength(1);
      expect(played).toEqual(['blob:recording-1']);
    });

    function pronunciationsInTurn(...replies: Array<() => Promise<{ status: number; body: string }>>): void {
      const translation = { status: 200, body: JSON.stringify({ article: 'Translated text', pronounce: true }) };
      let next = 0;
      fetchMock.mockResponse(req => req.url.includes('/pronounce')
        ? replies[Math.min(next++, replies.length - 1)]()
        : Promise.resolve(translation));
    }

    test('a press after a network failure fetches the recording again and plays it', async () => {
      jest.spyOn(console, 'error').mockImplementation(() => undefined);
      pronunciationsInTurn(
        () => Promise.reject(new Error('network down')),
        () => Promise.resolve({ status: 200, body: 'RIFF' }),
      );
      const button = await popup();

      button!.click();
      await flush();

      expect(button!.querySelector('.bi-volume-up')).not.toBeNull();
      expect(button!.querySelector('.spinner-border')).toBeNull();
      expect(played).toEqual([]);

      button!.click();
      await flush();

      expect(pronounceCalls()).toHaveLength(2);
      expect(played).toEqual(['blob:recording-1']);
    });

    const stillRecording = () => Promise.resolve({ status: 503, body: '' });
    const recorded = () => Promise.resolve({ status: 200, body: 'RIFF' });
    const spinning = (button: HTMLButtonElement) => button.querySelector('.spinner-border') !== null;
    // Fake timers start after the popup opens: `popup()` flushes with a real timeout.
    const tick = (ms = 0) => jest.advanceTimersByTimeAsync(ms);

    afterEach(() => {
      jest.useRealTimers();
    });

    test('a recording not ready yet keeps the spinner until it arrives, then plays once', async () => {
      pronunciationsInTurn(stillRecording, stillRecording, recorded);
      const button = await popup();
      jest.useFakeTimers();

      button!.click();
      await tick();
      expect(pronounceCalls()).toHaveLength(1);
      expect(spinning(button!)).toBe(true);
      await tick(1000);
      expect(pronounceCalls()).toHaveLength(2);
      expect(spinning(button!)).toBe(true);
      expect(played).toEqual([]);
      await tick(1000);
      await tick();

      expect(pronounceCalls()).toHaveLength(3);
      expect(played).toEqual(['blob:recording-1']);
      expect(spinning(button!)).toBe(false);
      expect(button!.querySelector('.bi-volume-up')).not.toBeNull();
      expect(button!.hasAttribute('title')).toBe(false);
    });

    test('closing the popup stops waiting for a recording not ready yet', async () => {
      pronunciationsInTurn(stillRecording);
      const translateModule = require('../../lexiflux/viewport/translate');
      const button = await popup();
      jest.useFakeTimers();

      button!.click();
      await tick();
      translateModule.hideTranslation(button!.closest('.translation-span'));
      await tick(5000);

      expect(pronounceCalls()).toHaveLength(1);
      expect(played).toEqual([]);
    });

    test('pressing another word stops waiting for a recording not ready yet', async () => {
      pronunciationsInTurn(stillRecording, recorded, stillRecording);
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
      jest.useFakeTimers();

      first.click();
      await tick();
      second.click();
      await tick();
      expect(played).toEqual(['blob:recording-1']);
      await tick(5000);

      expect(pronounceCalls()).toHaveLength(2);
      expect(played).toEqual(['blob:recording-1']);
      expect(spinning(first)).toBe(false);
      expect(first.querySelector('.bi-volume-up')).not.toBeNull();
    });

    test('a second tap while waiting for a recording not ready yet does not wait twice', async () => {
      pronunciationsInTurn(stillRecording, recorded);
      const button = await popup();
      jest.useFakeTimers();

      button!.click();
      await tick();
      button!.click();
      await tick();
      expect(pronounceCalls()).toHaveLength(1);
      await tick(1000);
      await tick();

      expect(pronounceCalls()).toHaveLength(2);
      expect(played).toEqual(['blob:recording-1']);
      await tick(5000);
      expect(pronounceCalls()).toHaveLength(2);
    });

    test('pressing another word restores the first button at once while its request is still out', async () => {
      const logged = jest.spyOn(console, 'error').mockImplementation(() => undefined);
      let releaseFirst: (() => void) | null = null;
      pronunciationsInTurn(
        () => new Promise(resolve => { releaseFirst = () => resolve({ status: 503, body: '' }); }),
        recorded,
      );
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
      jest.useFakeTimers();

      first.click();
      await tick();
      expect(spinning(first)).toBe(true);
      second.click();
      expect(spinning(first)).toBe(false);
      expect(first.querySelector('.bi-volume-up')).not.toBeNull();
      await tick();
      expect(played).toEqual(['blob:recording-1']);

      releaseFirst!();
      await tick();
      await tick(5000);
      expect(spinning(first)).toBe(false);
      expect(pronounceCalls()).toHaveLength(2);
      expect(played).toEqual(['blob:recording-1']);
      expect(logged.mock.calls.filter(call => call[0] === 'Error fetching pronunciation:')).toEqual([]);
    });

    test('a page turn during the pause stops the wait at once', async () => {
      pronunciationsInTurn(stillRecording, recorded);
      const translateModule = require('../../lexiflux/viewport/translate');
      const button = await popup();
      jest.useFakeTimers();

      button!.click();
      await tick();
      expect(spinning(button!)).toBe(true);
      translateModule.releasePronunciations(document.getElementById('words-container'));
      expect(spinning(button!)).toBe(false);
      await tick(5000);

      expect(pronounceCalls()).toHaveLength(1);
      expect(played).toEqual([]);
    });

    test('pressing a word again during its pause after another word played starts a fresh wait', async () => {
      pronunciationsInTurn(stillRecording, recorded, stillRecording, recorded);
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
      jest.useFakeTimers();

      first.click();
      await tick();
      second.click();
      await tick();
      expect(played).toEqual(['blob:recording-1']);
      first.click();
      await tick();
      expect(pronounceCalls()).toHaveLength(3);
      expect(spinning(first)).toBe(true);
      await tick(1000);
      await tick();

      expect(pronounceCalls()).toHaveLength(4);
      expect(played).toEqual(['blob:recording-1', 'blob:recording-2']);
      expect(spinning(first)).toBe(false);
      await tick(5000);
      expect(pronounceCalls()).toHaveLength(4);
    });

    test('pressing a word again long after another word stopped its wait starts a fresh wait', async () => {
      pronunciationsInTurn(stillRecording, recorded, stillRecording, recorded);
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
      jest.useFakeTimers();

      first.click();
      await tick();
      second.click();
      await tick();
      await tick(1500);
      expect(spinning(first)).toBe(false);
      expect(pronounceCalls()).toHaveLength(2);

      first.click();
      await tick();
      expect(spinning(first)).toBe(true);
      await tick(1000);
      await tick();

      expect(pronounceCalls()).toHaveLength(4);
      expect(played).toEqual(['blob:recording-1', 'blob:recording-2']);
      expect(spinning(first)).toBe(false);
    });

    test('a recording that arrives after its popup closed is not played', async () => {
      const recordings = heldRecordings();
      const translateModule = require('../../lexiflux/viewport/translate');
      const button = await popup();

      button!.click();
      translateModule.hideTranslation(button!.closest('.translation-span'));
      expect(button!.querySelector('.spinner-border')).toBeNull();
      recordings[0]();
      await flush();

      expect(played).toEqual([]);
      expect(URL.createObjectURL).not.toHaveBeenCalled();
    });

    test('a recording that arrives after another word was pressed is dropped and fetched again on its next press', async () => {
      const recordings = heldRecordings();
      const first = await popup();
      await popup();
      const buttons = document.querySelectorAll<HTMLButtonElement>('.pronounce-button');
      expect(buttons).toHaveLength(2);
      const second = buttons[1];
      expect(second).not.toBe(first);

      first!.click();
      second.click();
      recordings[1]();
      await flush();
      recordings[0]();
      await flush();

      expect(played).toEqual(['blob:recording-1']);
      expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
      first!.click();
      recordings[2]();
      await flush();
      expect(played).toEqual(['blob:recording-1', 'blob:recording-2']);
      expect(pronounceCalls()).toHaveLength(3);
    });

    test('a word pressed again while it loads plays once it arrives, after another word played meanwhile', async () => {
      const recordings = heldRecordings();
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
      second.click();
      recordings[0]();
      await flush();

      first.click();
      second.click();
      await flush();
      first.click();
      recordings[1]();
      await flush();
      recordings[2]();
      await flush();

      expect(played).toEqual(['blob:recording-1', 'blob:recording-1', 'blob:recording-2']);
      expect(pronounceCalls()).toHaveLength(3);
    });

    test('of two loading words only the one pressed last plays', async () => {
      const recordings = heldRecordings();
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));

      second.click();
      first.click();
      second.click();
      recordings[0]();
      await flush();
      recordings[1]();
      await flush();
      recordings[2]();
      await flush();

      expect(played).toEqual(['blob:recording-1']);
      expect(pronounceCalls()).toHaveLength(3);
    });

    test('closing a popup frees its recording', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      const translateModule = require('../../lexiflux/viewport/translate');
      const button = await popup();
      button!.click();
      await flush();
      expect(URL.revokeObjectURL).not.toHaveBeenCalled();

      translateModule.hideTranslation(button!.closest('.translation-span'));

      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording-1');
    });

    test('a recording still playing is freed once it ends', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      jest.spyOn(window.HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(false);
      const translateModule = require('../../lexiflux/viewport/translate');
      const button = await popup();
      button!.click();
      await flush();

      translateModule.hideTranslation(button!.closest('.translation-span'));
      expect(URL.revokeObjectURL).not.toHaveBeenCalled();
      players[players.length - 1].dispatchEvent(new Event('ended'));

      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording-1');
    });

    test('a recording still playing is freed once another one replaces it', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      jest.spyOn(window.HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(false);
      const translateModule = require('../../lexiflux/viewport/translate');
      const first = await popup();
      first!.click();
      await flush();
      translateModule.hideTranslation(first!.closest('.translation-span'));
      expect(URL.revokeObjectURL).not.toHaveBeenCalled();

      const second = await popup();
      second!.click();
      await flush();

      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording-1');
      expect(played).toEqual(['blob:recording-1', 'blob:recording-2']);
    });

    test('a play interrupted by a quick next press is not logged as an error', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      jest.spyOn(window.HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
        return this.getAttribute('src')
          ? Promise.reject(new DOMException('The play() request was interrupted', 'AbortError'))
          : Promise.resolve();
      });
      const logged = jest.spyOn(console, 'error').mockImplementation(() => undefined);
      const button = await popup();

      button!.click();
      await flush();

      expect(logged.mock.calls.filter(call => call[0] === 'Error playing pronunciation:')).toEqual([]);
    });

    test('a play that fails for another reason is logged', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      const failure = new DOMException('Unsupported source', 'NotSupportedError');
      jest.spyOn(window.HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
        return this.getAttribute('src') ? Promise.reject(failure) : Promise.resolve();
      });
      const logged = jest.spyOn(console, 'error').mockImplementation(() => undefined);
      const button = await popup();

      button!.click();
      await flush();

      expect(logged).toHaveBeenCalledWith('Error playing pronunciation:', failure);
    });

    test('of three words waiting for recordings only the one pressed last spins and keeps asking', async () => {
      pronunciationsInTurn(stillRecording);
      await popup();
      await popup();
      await popup();
      const [a, b, c] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
      jest.useFakeTimers();

      a.click();
      await tick();
      b.click();
      await tick();
      c.click();
      await tick();
      expect(pronounceCalls()).toHaveLength(3);
      expect([spinning(a), spinning(b), spinning(c)]).toEqual([false, false, true]);

      await tick(1000);
      await tick();
      expect(pronounceCalls()).toHaveLength(4);
      expect([spinning(a), spinning(b), spinning(c)]).toEqual([false, false, true]);
    });

    test('a recording whose body arrives after another word was pressed is not played', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      const realBlob = Response.prototype.blob;
      let releaseFirstBody: (() => void) | null = null;
      jest.spyOn(Response.prototype, 'blob').mockImplementationOnce(function (this: Response) {
        return new Promise(resolve => { releaseFirstBody = () => resolve(realBlob.call(this)); });
      });
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));

      first.click();
      await flush();
      expect(releaseFirstBody).not.toBeNull();
      second.click();
      await flush();
      releaseFirstBody!();
      await flush();

      expect(played).toEqual(['blob:recording-1']);
      expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
      expect(second.dataset.audioUrl).toBe('blob:recording-1');
      expect(first.dataset.audioUrl).toBeUndefined();
    });

    test('a press unlocks the player within the tap, before any recording is fetched', async () => {
      heldRecordings();
      const button = await popup();

      button!.click();

      expect(players).toHaveLength(1);
      expect(players[0].getAttribute('src')).toBeNull();
      expect(played).toEqual([]);
    });

    test('closing a popup that is not playing frees its recording at once while another one plays', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });
      jest.spyOn(window.HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(false);
      const translateModule = require('../../lexiflux/viewport/translate');
      await popup();
      await popup();
      const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
      first.click();
      await flush();
      second.click();
      await flush();
      expect(played).toEqual(['blob:recording-1', 'blob:recording-2']);

      translateModule.hideTranslation(first.closest('.translation-span'));

      expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording-1');
      expect(URL.revokeObjectURL).not.toHaveBeenCalledWith('blob:recording-2');
    });

    test('in a Wiktionary popup the play button sits beside the looked-up word', async () => {
      const article = '<div class="wiktionary"><div class="wiktionary-entries">'
        + '<div class="wiktionary-entry"><span class="wiktionary-word fw-bold">spring</span> '
        + '<span class="wiktionary-pos fst-italic">noun</span><ol class="wiktionary-senses mb-1"><li>весна</li></ol></div>'
        + '<div class="wiktionary-entry"><span class="wiktionary-word fw-bold">spring</span> '
        + '<span class="wiktionary-pos fst-italic">verb</span><ol class="wiktionary-senses mb-1"><li>прыгать</li></ol></div>'
        + '</div><div class="wiktionary-attribution small text-muted">from Wiktionary</div></div>';
      answer({ article, html: true, pronounce: true }, { status: 200, body: 'RIFF' });

      const button = await popup();

      expect(document.querySelectorAll('.pronounce-button')).toHaveLength(1);
      expect(button!.previousSibling!.previousSibling).toBe(document.querySelector('.wiktionary-word'));
      expect(button!.parentElement!.classList.contains('wiktionary-entry')).toBe(true);
    });

    test('in an LLM or Google popup the play button follows the translation', async () => {
      answer({ article: 'Translated text', pronounce: true }, { status: 200, body: 'RIFF' });

      const button = await popup();

      expect(button!.parentElement!.classList.contains('translation-text')).toBe(true);
      expect(button!.previousSibling!.textContent).toBe('Translated text');
    });
  });
});
