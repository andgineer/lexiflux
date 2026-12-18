import { log } from './utils';
import { viewport } from './viewport';
import { spanManager, TranslationSpan } from './TranslationSpanManager';
import { ArticleStreamEvent, CUT_OFF_ERROR, escapeHtml, markdownEmphasis, readNdjson } from './articleStream';
import { closeAllFollowUps, closeFollowUps, openFollowUps } from './followUps';


interface TranslationResponse {
  article?: string;
  error?: boolean;
  html?: boolean;
  url?: string | null;
  window?: boolean | null;
  pronounce?: boolean;
}

let currentSelection: {
  wordIds: number[] | null;
  updatedPanels: Set<string>;
} = {
  wordIds: null,
  updatedPanels: new Set()
};

let dictionaryWindows: { [key: string]: Window | null } = {};

// The words of the latest selection while its popup is open; book chat asks about them.
let popupSelection: number[] | null = null;
const popupSelectionListeners: (() => void)[] = [];

let panelStreams: { [articleId: string]: AbortController } = {};

let pronunciationAudio: HTMLAudioElement | null = null;
let pronunciationWait: { button: HTMLButtonElement; controller: AbortController } | null = null;
let pendingRevokeUrl: string | null = null;

const PLAY_ICON = '<span class="bi bi-volume-up" aria-hidden="true"></span>';
const PLAY_SPINNER = '<span class="spinner-border spinner-border-sm" aria-hidden="true"></span>';
// A recording that fails at once still answers 503, so the retries must not hammer the server.
const PRONOUNCE_RETRY_MS = 1000;

// Trimmed: `keep-line-breaks` panels render the surrounding newlines as blank lines.
const CUT_OFF_NOTICE = `
  <div class="alert alert-info mt-2" role="alert">
    <p class="mb-0">The answer was cut off. Please retry.</p>
  </div>
`.trim();

function sendTranslationRequest(selectedRange: Range | null = null): void {
  const activePanelId = getActiveLexicalArticleId();
  const initialWordIds = getWordIds(selectedRange);

  if (!shouldSendRequest(selectedRange, activePanelId, initialWordIds)) {
    return;
  }

  if (initialWordIds === null || initialWordIds.length === 0) {
    console.log('No word IDs to translate');
    return;
  }

  // Get extended word IDs
  const extendedWordIds = Array.from(spanManager.getExtendedWordIds(initialWordIds)).sort((a, b) => a - b);

  // Only handle translation spans if there's a new selection
  if (selectedRange) {
    const spansToRemove = spanManager.getAffectedSpans(initialWordIds);
    spansToRemove.forEach(spanId => {
      const span = document.getElementById(`translation-word-${spanId}`);
      if (span) {
        hideTranslation(span as HTMLElement);
      }
    });

    handleInTextTranslation(selectedRange, extendedWordIds);
    setPopupSelection(extendedWordIds);
  }

  currentSelection.wordIds = extendedWordIds;

  if (activePanelId) {
    const lexicalArticle = lexicalArticleNumFromId(activePanelId);
    if (lexicalArticle && !currentSelection.updatedPanels.has(lexicalArticle)) {
      handleLexicalArticleUpdate(activePanelId, extendedWordIds);
    }
  }
}

function setPopupSelection(wordIds: number[] | null): void {
  if (popupSelection === wordIds) return;
  popupSelection = wordIds;
  popupSelectionListeners.forEach(listener => listener());
}

function getPopupSelection(): number[] | null {
  return popupSelection;
}

function onPopupSelectionChange(listener: () => void): void {
  popupSelectionListeners.push(listener);
}

function getWordIds(selectedRange: Range | null): number[] | null {
  return selectedRange ? getWordIdsFromRange(selectedRange) : currentSelection.wordIds;
}

function shouldSendRequest(selectedRange: Range | null, activePanelId: string | null, wordIds: number[] | null): boolean {
  if (!selectedRange && (!activePanelId || currentSelection.updatedPanels.has(activePanelId)) && currentSelection.wordIds === null) {
    return false;
  }
  if (!wordIds || wordIds.length === 0) {
    return false;
  }
  return true;
}

function handleInTextTranslation(selectedRange: Range, wordIds: number[]): void {
  // Create new translation span
  const firstWordId = wordIds[0];
  const lastWordId = wordIds[wordIds.length - 1];
  const extendedRange = createRangeFromWords(firstWordId, lastWordId);
  const translationSpan = createTranslationSpanWithSpinner(extendedRange);
  const params = createRequestParams(wordIds, '0');

  makeRequest(params)
    .then(result => {
      if (result) {
        updateTranslationSpan(result.data, translationSpan, params);
        // Update span manager
        spanManager.addSpan(firstWordId, lastWordId);
      } else {
        showErrorInTranslationSpan(translationSpan);
      }
    })
    .catch(() => {
      showErrorInTranslationSpan(translationSpan);
    });
}

function createRangeFromWords(firstWordId: number, lastWordId: number): Range {
  const container = document.getElementById('words-container');
  if (!container) throw new Error('Words container not found');

  const firstWord = document.getElementById(`word-${firstWordId}`);
  const lastWord = document.getElementById(`word-${lastWordId}`);

  if (!firstWord || !lastWord) throw new Error('First or last word not found');

  const range = document.createRange();
  range.setStart(firstWord, 0);
  range.setEnd(lastWord, lastWord.childNodes.length);
  return range;
}

function handleLexicalArticleUpdate(activePanelId: string, wordIds: number[]): void {
  const lexicalArticle = lexicalArticleNumFromId(activePanelId);
  if (!lexicalArticle || currentSelection.updatedPanels.has(lexicalArticle)) {
    return;
  }
  if (panelStreams[lexicalArticle] && !panelStreams[lexicalArticle].signal.aborted) {
    return;
  }
  showSpinnerInLexicalPanel(lexicalArticle);
  streamLexicalArticle(lexicalArticle, createRequestParams(wordIds, lexicalArticle));
}

function abortPanelStream(articleId: string): void {
  const controller = panelStreams[articleId];
  if (controller) {
    controller.abort();
    delete panelStreams[articleId];
  }
}

function abortAllPanelStreams(): void {
  Object.keys(panelStreams).forEach(abortPanelStream);
}

async function streamLexicalArticle(articleId: string, params: URLSearchParams): Promise<void> {
  abortPanelStream(articleId);
  closeFollowUps(articleId);
  const controller = new AbortController();
  panelStreams[articleId] = controller;
  const contentDiv = document.getElementById(`lexical-content-${articleId}`) as HTMLElement;
  const iframe = document.getElementById(`lexical-frame-${articleId}`) as HTMLIFrameElement | null;
  let buffer = '';
  let failed = false;
  let sawDone = false;
  let sawSite = false;

  const onEvent = (event: ArticleStreamEvent): void => {
    if (controller.signal.aborted || !contentDiv) {
      return;
    }
    switch (event.event) {
      case 'delta':
      case 'replace':
        buffer = event.event === 'delta' ? buffer + (event.text || '') : (event.text || '');
        contentDiv.innerHTML = markdownEmphasis(buffer);
        if (iframe) iframe.style.display = 'none';
        break;
      case 'error':
        failed = true;
        contentDiv.innerHTML = event.kind === CUT_OFF_ERROR
          ? markdownEmphasis(buffer) + (event.html || '')
          : (event.html || '');
        if (iframe) iframe.style.display = 'none';
        break;
      case 'site':
        sawSite = true;
        showSiteInLexicalPanel(articleId, event.url || '', !!event.window);
        break;
      case 'done':
        sawDone = true;
        if (!failed) {
          currentSelection.updatedPanels.add(articleId);
          if (!sawSite) {
            openFollowUps(articleId, params, buffer);
          }
        }
        break;
    }
  };

  try {
    const response = await fetch(`/translate/stream?${params.toString()}`, { signal: controller.signal });
    if (!response.ok || !response.body) {
      throw new Error(`Article stream failed with status ${response.status}`);
    }
    await readNdjson(response.body.getReader(), onEvent);
    // The server always ends with `done`; without it the connection dropped mid-answer.
    if (!sawDone && !failed && !sawSite && !controller.signal.aborted) {
      if (buffer && contentDiv) {
        contentDiv.innerHTML = markdownEmphasis(buffer) + CUT_OFF_NOTICE;
      } else {
        showErrorInLexicalPanel(articleId);
      }
    }
  } catch (error) {
    if (!controller.signal.aborted) {
      console.error('Error in lexical article stream:', error);
      showErrorInLexicalPanel(articleId);
    }
  } finally {
    if (panelStreams[articleId] === controller) {
      delete panelStreams[articleId];
    }
  }
}

function createRequestParams(wordIds: number[], lexicalArticle: string): URLSearchParams {
  const params = new URLSearchParams({
    'word-ids': wordIds.join('.'),
    'book-code': viewport.bookCode,
    'book-page-number': viewport.pageNumber.toString(),
    'lexical-article': lexicalArticle,
  });

  return params;
}

function makeRequest(params: URLSearchParams): Promise<{ data: TranslationResponse; } | undefined> {
  const url = `/translate?${params.toString()}`;
  return fetch(url)
    .then(response => {
      if (!response.ok) {
        throw new Error('Network response was not ok');
      }
      return response.json();
    })
    .then((data: TranslationResponse) => {
      return { data };
    })
    .catch(error => {
      console.error('Error during translation:', error);
      throw error;
    });
}


function adjustNodeToNearestWord(node: Node, direction: 'forward' | 'backward'): Node {
  let currentNode: Node | null = node;

  while (currentNode && currentNode.nodeType === Node.TEXT_NODE) {
    const siblingProp = direction === 'forward' ? 'nextSibling' : 'previousSibling';
    const sibling = currentNode[siblingProp];

    if (sibling && sibling.nodeType === Node.ELEMENT_NODE &&
        (sibling as HTMLElement).classList.contains('word')) {
      return sibling;
    }
    currentNode = currentNode.parentNode;
  }

  if (currentNode instanceof HTMLElement) {
    if (currentNode.classList.contains('word')) {
      return currentNode;
    }
    const selector = direction === 'forward' ? '.word' : '.word:last-child';
    const closestWord = currentNode.querySelector(selector);
    return closestWord || currentNode;
  }

  return currentNode || node;
}

function adjustRangeToWholeWords(range: Range): void {
  const startNode = adjustNodeToNearestWord(range.startContainer, 'forward');
  const endNode = adjustNodeToNearestWord(range.endContainer, 'backward');

  if (startNode instanceof HTMLElement) {
    range.setStartBefore(startNode);
  } else if (startNode.nodeType === Node.TEXT_NODE) {
    range.setStart(startNode, 0);
  }

  if (endNode instanceof HTMLElement) {
    range.setEndAfter(endNode);
  } else if (endNode.nodeType === Node.TEXT_NODE) {
    range.setEnd(endNode, endNode.textContent?.length || 0);
  }
}

function getWordIdsFromRange(range: Range): number[] {
  const container = document.getElementById('words-container');
  if (!container) return [];

  const wordIds: number[] = [];
  let currentNode: Node | null = range.startContainer;

  // Check if the range starts inside a word
  if (currentNode.nodeType === Node.TEXT_NODE && currentNode.parentNode &&
      (currentNode.parentNode as HTMLElement).classList.contains('word')) {
    currentNode = currentNode.parentNode;
  }

  // Include the first word if it's partially selected
  if (currentNode.nodeType === Node.ELEMENT_NODE &&
      (currentNode as HTMLElement).classList.contains('word')) {
    const id = (currentNode as HTMLElement).id.replace('word-', '');
    wordIds.push(parseInt(id, 10));
  }

  // Move to the next node if we're not already at the end
  if (currentNode !== range.endContainer) {
    currentNode = getNextNode(currentNode);
  }

  while (currentNode && container.contains(currentNode)) {
    if (currentNode.nodeType === Node.ELEMENT_NODE &&
        (currentNode as HTMLElement).classList.contains('word')) {
      const id = (currentNode as HTMLElement).id.replace('word-', '');
      wordIds.push(parseInt(id, 10));
    }

    if (currentNode === range.endContainer) break;
    currentNode = getNextNode(currentNode);
  }

  return wordIds;
}

function createTranslationSpanWithSpinner(range: Range): HTMLSpanElement {
  const translationSpan = document.createElement('span');
  translationSpan.className = 'translation-span d-inline-block position-relative';

  const spinnerDiv = document.createElement('div');
  spinnerDiv.className = 'd-flex justify-content-center align-items-center';
  spinnerDiv.innerHTML = `
    <div class="spinner-border spinner-border-sm text-primary" role="status">
      <span class="visually-hidden">Loading...</span>
    </div>
  `;

  const translationTextDiv = document.createElement('div');
  translationTextDiv.className = 'translation-text text-center text-muted small mb-1';

  const originalTextDiv = document.createElement('div');
  originalTextDiv.className = 'original-text bg-light p-1 rounded';

  translationSpan.appendChild(spinnerDiv);
  translationSpan.appendChild(translationTextDiv);
  translationSpan.appendChild(originalTextDiv);

  // Adjust the range to include only selected words
  adjustRangeToWholeWords(range);

  // Clone the contents of the adjusted range
  const contents = range.cloneContents();
  originalTextDiv.appendChild(contents);

  // Replace the range contents with the translation span
  range.deleteContents();
  range.insertNode(translationSpan);

  // Assign a unique ID to the translation span
  const firstWordSpan = originalTextDiv.querySelector('.word');
  if (firstWordSpan) {
    translationSpan.id = 'translation-' + firstWordSpan.id;
  }

  // Create a new range for the original text and select it
  const selection = window.getSelection();
  if (selection) {
    const newRange = document.createRange();
    // Select all content within the originalTextDiv
    newRange.selectNodeContents(originalTextDiv);
    selection.removeAllRanges();
    selection.addRange(newRange);
  }

  viewport.adjustTopTranslationSpans();
  return translationSpan;
}

function updateTranslationSpan(data: TranslationResponse, translationSpan: HTMLSpanElement, params: URLSearchParams): void {
  // Remove the spinner
  const spinner = translationSpan.querySelector('.spinner-border');
  if (spinner) {
    spinner.remove();
  }

  const translationTextDiv = translationSpan.querySelector('.translation-text') as HTMLElement;
  const originalTextDiv = translationSpan.querySelector('.original-text') as HTMLElement;

  if (data.article) {
    // Error HTML comes from the server's autoescaped template and dictionary HTML is escaped
    // as the server builds it; other article text is plain translator output.
    translationTextDiv.innerHTML = data.error || data.html
      ? data.article
      : markdownEmphasis(escapeHtml(data.article.trim())).replace(/\n/g, '<br>');
    if (data.pronounce) {
      const button = createPlayButton(params);
      const word = translationTextDiv.querySelector('.wiktionary-word');
      if (word) {
        word.after(' ', button);
      } else {
        translationTextDiv.appendChild(button);
      }
    }

    // Adjust width and wrapping
    adjustTranslationWidth(translationSpan, translationTextDiv, originalTextDiv);
  } else {
    showErrorInTranslationSpan(translationSpan);
  }

  ensureVisible(translationSpan);
}

function createPlayButton(params: URLSearchParams): HTMLButtonElement {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'btn btn-link p-0 ms-1 pronounce-button';
  button.setAttribute('aria-label', 'Play pronunciation');
  button.innerHTML = PLAY_ICON;

  // The reader's mouseup handler (main.ts) hides the popup and translates the selection.
  button.addEventListener('mouseup', event => event.stopPropagation());
  button.addEventListener('click', async event => {
    event.stopPropagation();
    unlockPronunciationAudio();
    // A tap on the waiting button keeps its wait, which plays on arrival as the latest press.
    if (pronunciationWait?.button === button) {
      return;
    }
    stopPronunciationWait();
    const cachedUrl = button.dataset.audioUrl;
    if (cachedUrl) {
      playPronunciation(cachedUrl);
      return;
    }
    const wait = { button, controller: new AbortController() };
    const { signal } = wait.controller;
    pronunciationWait = wait;
    button.innerHTML = PLAY_SPINNER;
    try {
      const url = `/pronounce?${params.toString()}`;
      let response = await fetch(url, { signal });
      while (response.status === 503) {
        await pauseUnlessAborted(PRONOUNCE_RETRY_MS, signal);
        // The server keeps recording an abandoned word, so its next press is fast.
        response = await fetch(url, { signal });
      }
      if (response.ok) {
        const blob = await response.blob();
        if (signal.aborted || !button.isConnected) {
          return;
        }
        const audioUrl = URL.createObjectURL(blob);
        button.dataset.audioUrl = audioUrl;
        playPronunciation(audioUrl);
      }
    } catch (error) {
      if (!signal.aborted) {
        console.error('Error fetching pronunciation:', error);
      }
    } finally {
      if (pronunciationWait === wait) {
        pronunciationWait = null;
        button.innerHTML = PLAY_ICON;
      }
    }
  });
  return button;
}

function stopPronunciationWait(): void {
  if (pronunciationWait) {
    pronunciationWait.controller.abort();
    pronunciationWait.button.innerHTML = PLAY_ICON;
    pronunciationWait = null;
  }
}

function pauseUnlessAborted(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    const onAbort = () => {
      clearTimeout(timer);
      reject(new DOMException('Aborted', 'AbortError'));
    };
    const timer = setTimeout(() => {
      signal.removeEventListener('abort', onAbort);
      resolve();
    }, ms);
    signal.addEventListener('abort', onAbort);
  });
}

function pronunciationPlayer(): HTMLAudioElement {
  if (!pronunciationAudio) {
    pronunciationAudio = new Audio();
    pronunciationAudio.addEventListener('ended', revokePendingUrl);
  }
  return pronunciationAudio;
}

// iOS Safari only lets a later play() (after the fetch) through if the element played within the tap.
function unlockPronunciationAudio(): void {
  const audio = pronunciationPlayer();
  if (!audio.getAttribute('src')) {
    audio.play().catch(() => undefined);
  }
}

function playPronunciation(url: string): void {
  const audio = pronunciationPlayer();
  audio.pause();
  audio.src = url;
  revokePendingUrl();
  audio.currentTime = 0;
  audio.play().catch(error => {
    // A quick next press interrupts the starting play(), which the browser rejects with AbortError.
    if (error?.name !== 'AbortError') {
      console.error('Error playing pronunciation:', error);
    }
  });
}

function revokePendingUrl(): void {
  if (pendingRevokeUrl) {
    URL.revokeObjectURL(pendingRevokeUrl);
    pendingRevokeUrl = null;
  }
}

export function releasePronunciations(translationSpan: HTMLElement): void {
  translationSpan.querySelectorAll<HTMLButtonElement>('.pronounce-button').forEach(button => {
    if (pronunciationWait?.button === button) {
      stopPronunciationWait();
    }
    const url = button.dataset.audioUrl;
    if (!url) {
      return;
    }
    delete button.dataset.audioUrl;
    const audio = pronunciationAudio;
    if (audio && audio.src === url && !audio.paused && !audio.ended) {
      pendingRevokeUrl = url;
    } else {
      URL.revokeObjectURL(url);
    }
  });
}

function adjustTranslationWidth(translationSpan: HTMLSpanElement, translationTextDiv: HTMLElement, originalTextDiv: HTMLElement): void {
  const maxWidth = viewport.bookPageScroller.offsetWidth - 40; // 20px padding on each side
  const buffer = 10; // Add a small buffer to prevent unnecessary wrapping

  const originalWidth = originalTextDiv.offsetWidth + buffer;
  const translationWidth = translationTextDiv.offsetWidth + buffer;

  translationSpan.style.maxWidth = `${maxWidth}px`;
  translationSpan.style.display = 'inline-block';

  if (translationWidth <= originalWidth) {
    // Translation fits within original text width
    translationSpan.style.width = `${originalWidth}px`;
  } else {
    // Translation is wider than original text
    translationSpan.style.width = `${Math.min(translationWidth, maxWidth)}px`;
    translationTextDiv.style.whiteSpace = 'normal';
    originalTextDiv.style.whiteSpace = 'normal';
    originalTextDiv.style.overflowX = 'visible';
  }

  // Ensure the original text is below the translation
  originalTextDiv.style.display = 'block';
  originalTextDiv.style.marginTop = '5px';
}

function hideTranslation(translationSpan: HTMLElement): void {
  const spanId = parseInt(translationSpan.id.replace('translation-word-', ''), 10);
  spanManager.removeSpan(spanId);
  if (popupSelection && popupSelection[0] === spanId) {
    setPopupSelection(null);
  }
  releasePronunciations(translationSpan);

  const parent = translationSpan.parentNode;
  if (parent) {
    const originalTextDiv = translationSpan.querySelector('.original-text');
    if (originalTextDiv) {
      // Move all child nodes of the original text div to the parent
      while (originalTextDiv.firstChild) {
        parent.insertBefore(originalTextDiv.firstChild, translationSpan);
      }
    }
    // Remove the translation span
    translationSpan.remove();
  }
}

function showErrorInTranslationSpan(translationSpan: HTMLSpanElement): void {
  const spinnerDiv = translationSpan.querySelector('div:first-child');
  if (spinnerDiv) {
    spinnerDiv.remove();
  }

  const translationTextDiv = translationSpan.querySelector('.translation-text') as HTMLElement;
  if (translationTextDiv) {
    translationTextDiv.className = 'alert alert-danger p-1 mb-1 d-flex align-items-center';
    translationTextDiv.setAttribute('role', 'alert');
    translationTextDiv.innerHTML = `
      <span class="me-2" aria-hidden="true">⚠️</span>
      <div>Translation failed</div>
    `;
  }

}

function showErrorInLexicalPanel(articleId: string): void {
  const contentDiv = document.getElementById(`lexical-content-${articleId}`) as HTMLElement;
  if (contentDiv) {
    contentDiv.innerHTML = `
      <div class="alert alert-danger" role="alert">
        Failed to load lexical article. Please try again.
      </div>
    `.trim();
  }
}

function getActiveLexicalArticleId(): string | null {
  const infoPanel = document.getElementById('lexical-panel');
  const isInfoPanelVisible = infoPanel ? infoPanel.classList.contains('show') : false;

  if (!isInfoPanelVisible) {
    return null;
  }

  const activeTabContent = document.querySelector('#lexicalPanelContent .tab-pane.active') as HTMLElement | null;
  return activeTabContent ? activeTabContent.id : null;
}

function lexicalArticleNumFromId(id: string | null): string {
  // from lexical article div ID get the number of the article
  if (!id) return '';
  const match = id.match(/-(\d+)$/);
  return match ? match[1] : '';
}

function getNextNode(node: Node): Node | null {
  if (node.firstChild) {
    return node.firstChild;
  }
  while (node) {
    if (node.nextSibling) {
      return node.nextSibling;
    }
    node = node.parentNode as Node;
  }
  return null;
}

function showSiteInLexicalPanel(articleId: string, url: string, inWindow: boolean): void {
  const contentDiv = document.getElementById(`lexical-content-${articleId}`) as HTMLElement;
  const iframe = document.getElementById(`lexical-frame-${articleId}`) as HTMLIFrameElement;
  const windowKey = `Lexical-${articleId}`;
  const windowFeatures = 'location=no,menubar=no,toolbar=no,scrollbars=yes,width=800,height=600';  // todo: width from window

  if (inWindow) {
    contentDiv.innerHTML = `
      <button id="openWindowButton-${articleId}" class="btn btn-primary btn-sm">Open in separate window</button>
    `;
    const openWindowButton = document.getElementById(`openWindowButton-${articleId}`);
    openWindowButton?.addEventListener('click', () => handleOpenLexicalWindow(url, windowKey, windowFeatures));
    openWindowButton?.click();
  } else {
    contentDiv.innerHTML = '';
    iframe.src = url;
    iframe.style.display = 'block';
  }
}

function openDictionaryWindow(url: string, windowKey: string, windowFeatures: string): Window | null {
  const newWindow = window.open(url, windowKey, windowFeatures);
  dictionaryWindows[windowKey] = newWindow;
  return newWindow;
}

function handleOpenLexicalWindow(url: string, windowKey: string, windowFeatures: string): void {
  let dictionaryWindow = dictionaryWindows[windowKey];
  if (!dictionaryWindow || dictionaryWindow.closed) {
    // The window is closed or does not exist, open a new one
    dictionaryWindow = openDictionaryWindow(url, windowKey, windowFeatures);
  } else {
    // The window is already open. Just change its URL and bring it into focus.
    try {
      dictionaryWindow.location.href = url;
      dictionaryWindow.focus();
    } catch (error) {
      // If changing the URL or focusing triggers an error, re-open the window.
      openDictionaryWindow(url, windowKey, windowFeatures);
    }
  }
}

function ensureVisible(element: HTMLSpanElement): void {
  if (element.getBoundingClientRect().bottom > viewport.bookPageScroller.getBoundingClientRect().bottom) {
    viewport.bookPageScroller.scrollTop += element.getBoundingClientRect().bottom - viewport.bookPageScroller.getBoundingClientRect().bottom;
  }
}

function showSpinnerInLexicalPanel(articleId: string): void {
  const contentDiv = document.getElementById(`lexical-content-${articleId}`) as HTMLElement;
  if (contentDiv) {
    contentDiv.innerHTML = `
      <div class="lexical-status d-flex flex-column align-items-center">
        <div class="spinner-border text-primary mb-3" role="status">
          <span class="visually-hidden">Loading...</span>
        </div>
        <p class="text-center text-muted">
          <small>Generating AI response. This may take a moment...</small>
        </p>
      </div>
    `.trim();
  }
}

function lexicalPanelSwitched(tabId: string): void {
  // Only send translation request if we have word IDs but haven't updated this panel yet
  if (currentSelection.wordIds !== null) {
    const lexicalArticle = lexicalArticleNumFromId(tabId);
    if (lexicalArticle && !currentSelection.updatedPanels.has(lexicalArticle)) {
      sendTranslationRequest(null);
    }
  }
}

function clearLexicalPanel(): void {
  abortAllPanelStreams();
  closeAllFollowUps();
  setPopupSelection(null);
  currentSelection.wordIds = null;
  currentSelection.updatedPanels.clear();

  const panelContent = document.getElementById('lexicalPanelContent');
  if (!panelContent) {
    console.error('Lexical panel content container is missing');
    return;
  }

  const tabPanes = panelContent.querySelectorAll('.lexical-content');
  tabPanes.forEach((pane) => {
    pane.innerHTML = '';
  });

  const iframes = panelContent.querySelectorAll('iframe');
  iframes.forEach((iframe) => {
    iframe.src = '';
  });
}

export {
  sendTranslationRequest, TranslationResponse, lexicalPanelSwitched, clearLexicalPanel, hideTranslation,
  getPopupSelection, onPopupSelectionChange,
};
