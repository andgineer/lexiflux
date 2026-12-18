import { ArticleStreamEvent, CUT_OFF_ERROR, escapeHtml, readNdjson } from './articleStream';

type TurnState = 'asking' | 'done' | 'cut';

interface Turn {
  id: number;
  question: string;
  answer: string;
  state: TurnState;
  errorHtml: string;
  unsent: boolean;
}

interface Conversation {
  articleId: string;
  params: URLSearchParams;
  article: string;
  turns: Turn[];
  controller: AbortController | null;
  root: HTMLElement;
  list: HTMLElement;
  field: HTMLInputElement;
  send: HTMLButtonElement;
  refusal: HTMLElement;
}

export const FOLLOW_UP_URL = '/translate/ask';
const REFUSED = new Set([400, 413, 422]);
const NOTE_CUT_OFF = 'The reply was cut off.';
const NOTE_NO_REPLY = 'No reply came.';
const NOTE_UNSENT = 'Not sent: the server could not be reached.';
const FALLBACK_REFUSAL = 'The question could not be sent.';

const conversations: { [articleId: string]: Conversation } = {};
let nextTurnId = 1;

export function csrfToken(): string {
  const cookie = document.cookie.split(';').find(item => item.trim().startsWith('csrftoken='));
  return cookie ? decodeURIComponent(cookie.split('=')[1]) : '';
}

function isAsking(conversation: Conversation): boolean {
  return conversation.turns.some(turn => turn.state === 'asking');
}

function updateSend(conversation: Conversation): void {
  conversation.send.disabled = isAsking(conversation) || !conversation.field.value.trim();
}

function cutNote(turn: Turn): string {
  if (turn.unsent) return NOTE_UNSENT;
  return turn.answer ? NOTE_CUT_OFF : NOTE_NO_REPLY;
}

function renderTurn(conversation: Conversation, turn: Turn): void {
  let element = conversation.list.querySelector<HTMLElement>(`[data-turn="${turn.id}"]`);
  if (!element) {
    element = document.createElement('div');
    element.className = 'follow-up-turn';
    element.dataset.turn = String(turn.id);
    conversation.list.appendChild(element);
  }
  element.dataset.state = turn.state;
  let html = `<p class="follow-up-question">${escapeHtml(turn.question)}</p>`;
  if (turn.answer) {
    html += `<p class="follow-up-answer">${escapeHtml(turn.answer)}</p>`;
  }
  if (turn.state === 'asking' && !turn.answer) {
    html += '<div class="follow-up-waiting"><span class="spinner-border spinner-border-sm text-primary" role="status"><span class="visually-hidden">Waiting for the reply...</span></span></div>';
  }
  if (turn.state === 'cut') {
    // The server's alert (busy, no keys) says more than a note; a cut-off reply only needs the note.
    const note = turn.errorHtml || `<span class="follow-up-cut-note">${escapeHtml(cutNote(turn))}</span>`;
    html += `<div class="follow-up-cut">${note}<button type="button" class="btn btn-outline-secondary btn-sm follow-up-retry">Retry</button></div>`;
  }
  element.innerHTML = html;
  const retryButton = element.querySelector<HTMLButtonElement>('.follow-up-retry');
  if (retryButton) {
    retryButton.disabled = isAsking(conversation);
    retryButton.addEventListener('click', () => void retry(conversation.articleId, turn.id));
  }
}

function renderAll(conversation: Conversation): void {
  conversation.turns.forEach(turn => renderTurn(conversation, turn));
  updateSend(conversation);
}

function showRefusal(conversation: Conversation, reason: string): void {
  conversation.refusal.textContent = reason;
  conversation.refusal.hidden = !reason;
}

function refuse(conversation: Conversation, turn: Turn, reason: string): void {
  conversation.turns = conversation.turns.filter(item => item !== turn);
  conversation.list.querySelector(`[data-turn="${turn.id}"]`)?.remove();
  const typed = conversation.field.value;
  // Back into the field to be shortened and sent again, ahead of anything typed since.
  conversation.field.value = typed ? `${turn.question} ${typed}` : turn.question;
  showRefusal(conversation, reason);
  renderAll(conversation);
}

function requestBody(conversation: Conversation, turn: Turn): string {
  const before = conversation.turns.slice(0, conversation.turns.indexOf(turn));
  return JSON.stringify({
    book_code: conversation.params.get('book-code'),
    book_page_number: Number(conversation.params.get('book-page-number')),
    word_ids: conversation.params.get('word-ids'),
    lexical_article: Number(conversation.articleId),
    article: conversation.article,
    // A reply that never finished is not something the model said.
    exchanges: before
      .filter(item => item.state === 'done')
      .map(({ question, answer }) => ({ question, answer })),
    question: turn.question,
  });
}

export async function refusalReason(response: Response): Promise<string> {
  try {
    const data = await response.json();
    return typeof data?.error === 'string' && data.error ? data.error : FALLBACK_REFUSAL;
  } catch {
    return FALLBACK_REFUSAL;
  }
}

async function run(conversation: Conversation, turn: Turn): Promise<void> {
  const controller = new AbortController();
  conversation.controller = controller;
  const { signal } = controller;
  const settle = (state: TurnState, change: Partial<Turn> = {}): void => {
    if (signal.aborted) return;
    Object.assign(turn, { state, ...change });
    renderAll(conversation);
  };
  try {
    let response: Response;
    try {
      response = await fetch(FOLLOW_UP_URL, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken() },
        body: requestBody(conversation, turn),
        signal,
      });
    } catch {
      settle('cut', { unsent: true });
      return;
    }
    if (signal.aborted) return;
    if (REFUSED.has(response.status)) {
      refuse(conversation, turn, await refusalReason(response));
      return;
    }
    if (!response.ok || !response.body) {
      settle('cut');
      return;
    }
    let ended = false;
    let failed = false;
    const onEvent = (event: ArticleStreamEvent): void => {
      if (signal.aborted) return;
      if (event.event === 'delta') {
        turn.answer += event.text || '';
      } else if (event.event === 'replace') {
        turn.answer = event.text || '';
      } else if (event.event === 'error') {
        failed = true;
        turn.errorHtml = event.kind === CUT_OFF_ERROR ? '' : (event.html || '');
      } else if (event.event === 'done') {
        ended = true;
      }
      renderTurn(conversation, turn);
    };
    try {
      await readNdjson(response.body.getReader(), onEvent);
    } catch {
      // A dropped connection keeps the text that came and is marked cut off below.
    }
    settle(ended && !failed ? 'done' : 'cut');
  } finally {
    if (conversation.controller === controller) {
      conversation.controller = null;
    }
  }
}

export async function ask(articleId: string): Promise<void> {
  const conversation = conversations[articleId];
  if (!conversation) return;
  const question = conversation.field.value.trim();
  if (!question || isAsking(conversation)) return;
  showRefusal(conversation, '');
  const turn: Turn = { id: nextTurnId++, question, answer: '', state: 'asking', errorHtml: '', unsent: false };
  conversation.turns.push(turn);
  conversation.field.value = '';
  renderAll(conversation);
  conversation.field.scrollIntoView?.({ block: 'nearest' });
  await run(conversation, turn);
}

export async function retry(articleId: string, turnId: number): Promise<void> {
  const conversation = conversations[articleId];
  const turn = conversation?.turns.find(item => item.id === turnId);
  if (!conversation || !turn || isAsking(conversation)) return;
  showRefusal(conversation, '');
  Object.assign(turn, { state: 'asking', answer: '', errorHtml: '', unsent: false });
  renderAll(conversation);
  await run(conversation, turn);
}

export function closeFollowUps(articleId: string): void {
  const conversation = conversations[articleId];
  if (conversation) {
    conversation.controller?.abort();
    delete conversations[articleId];
  }
  const root = document.getElementById(`lexical-chat-${articleId}`);
  if (root) root.innerHTML = '';
}

export function closeAllFollowUps(): void {
  document.querySelectorAll<HTMLElement>('.lexical-chat').forEach(root => {
    closeFollowUps(root.id.replace('lexical-chat-', ''));
  });
}

// Called when an AI article has finished; panels that take no questions have no chat element.
export function openFollowUps(articleId: string, params: URLSearchParams, article: string): void {
  closeFollowUps(articleId);
  const root = document.getElementById(`lexical-chat-${articleId}`);
  if (!root) return;
  root.innerHTML = `
    <div class="follow-up-turns"></div>
    <form class="follow-up-form d-flex gap-2">
      <input type="text" class="form-control form-control-sm follow-up-field" autocomplete="off"
             enterkeyhint="send" placeholder="Ask about this article" aria-label="Ask about this article">
      <button type="submit" class="btn btn-primary btn-sm follow-up-send" disabled>Send</button>
    </form>
    <p class="follow-up-refusal text-danger small mt-1 mb-0" hidden></p>
  `.trim();
  const conversation: Conversation = {
    articleId,
    params: new URLSearchParams(params),
    article,
    turns: [],
    controller: null,
    root,
    list: root.querySelector('.follow-up-turns') as HTMLElement,
    field: root.querySelector('.follow-up-field') as HTMLInputElement,
    send: root.querySelector('.follow-up-send') as HTMLButtonElement,
    refusal: root.querySelector('.follow-up-refusal') as HTMLElement,
  };
  conversations[articleId] = conversation;
  bindQuestionField(
    root.querySelector('form') as HTMLFormElement,
    conversation.field,
    () => updateSend(conversation),
    () => void ask(articleId),
  );
}

export function bindQuestionField(
  form: HTMLFormElement,
  field: HTMLInputElement,
  onInput: () => void,
  onSubmit: () => void,
): void {
  field.addEventListener('input', onInput);
  field.addEventListener('keydown', event => {
    // Enter that confirms an input-method composition is not a send.
    if (event.key === 'Enter' && event.isComposing) event.preventDefault();
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    onSubmit();
  });
}
