import { afterEach, beforeEach, describe, expect, test, vi } from 'vitest';
import type { TranslationResponse } from '../../src/reader/translate';
import { count, flush } from '../support/textPage';
import { TranslatePage } from '../support/translatePage';

let page: TranslatePage;

describe('Pronunciation button', () => {
  let played: string[];
  let players: HTMLMediaElement[];

  beforeEach(() => {
    page = new TranslatePage(count(60));
    taps = 0;
    played = [];
    players = [];
    vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
      players.push(this);
      // A play() with no source is the tap's unlock of the player, not a recording.
      const src = this.getAttribute('src');
      if (src) {
        played.push(src);
      }
      return Promise.resolve();
    });
    vi.spyOn(window.HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    let recordings = 0;
    URL.createObjectURL = vi.fn(() => `blob:recording-${++recordings}`);
    URL.revokeObjectURL = vi.fn();
  });

  afterEach(() => {
    page.remove();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  const WITH_SOUND: TranslationResponse = { article: 'Translated text', pronounce: true };
  type Reply = () => Promise<Response>;
  const recorded: Reply = async () => new Response('RIFF');
  const stillRecording: Reply = async () => new Response('', { status: 503 });

  function replies(translation: TranslationResponse, reply: Reply): void {
    page.answer = url => url.startsWith('/pronounce') ? reply() : Response.json(translation);
  }

  function heldRecordings(): Array<() => void> {
    const pending: Array<() => void> = [];
    replies(WITH_SOUND, () => new Promise(resolve => pending.push(() => resolve(new Response('RIFF')))));
    return pending;
  }

  // Each popup is over two words of its own, away from the others.
  let taps = 0;
  async function popup(): Promise<HTMLButtonElement | null> {
    const first = 1 + 4 * taps++;
    page.select(first, first + 1);
    await flush();
    return page.popups()[page.popups().length - 1].querySelector<HTMLButtonElement>(
      '.translation-text button[aria-label="Play recording"]',
    );
  }

  const pronounceCalls = () => page.connection.to('/pronounce');

  test('there is no play button without pronunciation', async () => {
    replies({ article: 'Translated text' }, recorded);
    expect(await popup()).toBeNull();
  });

  test('a play press fetches the recording once and replays it', async () => {
    replies(WITH_SOUND, recorded);
    const button = await popup();
    expect(button).not.toBeNull();
    expect(button!.querySelector('svg')).not.toBeNull();
    const containerClicks = vi.fn();
    page.text.words.addEventListener('click', containerClicks);

    button!.click();
    await flush();
    button!.click();
    await flush();

    const calls = pronounceCalls();
    expect(calls).toHaveLength(1);
    const params = new URL(calls[0].url, 'http://localhost').searchParams;
    expect(params.get('word-ids')).toBe('1.2');
    expect(params.get('book-code')).toBe('test-book');
    expect(URL.createObjectURL).toHaveBeenCalledTimes(1);
    expect(played).toEqual(['blob:recording-1', 'blob:recording-1']);
    expect(containerClicks).not.toHaveBeenCalled();
    expect(button!.querySelector('svg')).not.toBeNull();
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

  function pronunciationsInTurn(...turns: Reply[]): void {
    let next = 0;
    replies(WITH_SOUND, () => turns[Math.min(next++, turns.length - 1)]());
  }

  test('a press after a network failure fetches the recording again and plays it', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    pronunciationsInTurn(
      () => Promise.reject(new Error('network down')),
      recorded,
    );
    const button = await popup();

    button!.click();
    await flush();

    expect(button!.querySelector('svg')).not.toBeNull();
    expect(button!.querySelector('.spinner')).toBeNull();
    expect(played).toEqual([]);

    button!.click();
    await flush();

    expect(pronounceCalls()).toHaveLength(2);
    expect(played).toEqual(['blob:recording-1']);
  });

  test('without a connection the wait goes on until the recording can be had', async () => {
    replies(WITH_SOUND, recorded);
    const button = await popup();
    page.connection.reachable = false;

    button!.click();
    await flush();
    expect(button!.querySelector('.spinner')).not.toBeNull();
    expect(page.translate.selection).toMatchObject({ canPlay: true, waitingForSound: true });

    page.connection.restore();
    await flush();
    expect(played).toEqual(['blob:recording-1']);
    expect(page.translate.selection).toMatchObject({ canPlay: true, waitingForSound: false });
  });

  const spinning = (button: HTMLButtonElement) => button.querySelector('.spinner') !== null;
  // Fake timers start after the popup opens: `popup()` flushes with a real timeout.
  const tick = (ms = 0) => vi.advanceTimersByTimeAsync(ms);

  test('a recording not ready yet keeps the spinner until it arrives, then plays once', async () => {
    pronunciationsInTurn(stillRecording, stillRecording, recorded);
    const button = await popup();
    vi.useFakeTimers();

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
    expect(button!.querySelector('svg')).not.toBeNull();
    expect(button!.hasAttribute('title')).toBe(false);
  });

  test('closing the popup stops waiting for a recording not ready yet', async () => {
    pronunciationsInTurn(stillRecording);
    const button = await popup();
    vi.useFakeTimers();

    button!.click();
    await tick();
    page.translate.hide(button!.closest('.translation-span')!);
    await tick(5000);

    expect(pronounceCalls()).toHaveLength(1);
    expect(played).toEqual([]);
  });

  test('pressing another word stops waiting for a recording not ready yet', async () => {
    pronunciationsInTurn(stillRecording, recorded, stillRecording);
    await popup();
    await popup();
    const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
    vi.useFakeTimers();

    first.click();
    await tick();
    second.click();
    await tick();
    expect(played).toEqual(['blob:recording-1']);
    await tick(5000);

    expect(pronounceCalls()).toHaveLength(2);
    expect(played).toEqual(['blob:recording-1']);
    expect(spinning(first)).toBe(false);
    expect(first.querySelector('svg')).not.toBeNull();
  });

  test('a second tap while waiting for a recording not ready yet does not wait twice', async () => {
    pronunciationsInTurn(stillRecording, recorded);
    const button = await popup();
    vi.useFakeTimers();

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
    const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    let releaseFirst: (() => void) | null = null;
    pronunciationsInTurn(
      () => new Promise(resolve => { releaseFirst = () => resolve(new Response('', { status: 503 })); }),
      recorded,
    );
    await popup();
    await popup();
    const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
    vi.useFakeTimers();

    first.click();
    await tick();
    expect(spinning(first)).toBe(true);
    second.click();
    expect(spinning(first)).toBe(false);
    expect(first.querySelector('svg')).not.toBeNull();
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
    const button = await popup();
    vi.useFakeTimers();

    button!.click();
    await tick();
    expect(spinning(button!)).toBe(true);
    page.translate.leavePage();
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
    vi.useFakeTimers();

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
    vi.useFakeTimers();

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
    const button = await popup();

    button!.click();
    page.translate.hide(button!.closest('.translation-span')!);
    expect(button!.querySelector('.spinner')).toBeNull();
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
    replies(WITH_SOUND, recorded);
    const button = await popup();
    button!.click();
    await flush();
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();

    page.translate.hide(button!.closest('.translation-span')!);

    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording-1');
  });

  test('a recording still playing is freed once it ends', async () => {
    replies(WITH_SOUND, recorded);
    vi.spyOn(window.HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(false);
    const button = await popup();
    button!.click();
    await flush();

    page.translate.hide(button!.closest('.translation-span')!);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    players[players.length - 1].dispatchEvent(new Event('ended'));

    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording-1');
  });

  test('a recording still playing is freed once another one replaces it', async () => {
    replies(WITH_SOUND, recorded);
    vi.spyOn(window.HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(false);
    const first = await popup();
    first!.click();
    await flush();
    page.translate.hide(first!.closest('.translation-span')!);
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();

    const second = await popup();
    second!.click();
    await flush();

    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:recording-1');
    expect(played).toEqual(['blob:recording-1', 'blob:recording-2']);
  });

  test('a play interrupted by a quick next press is not logged as an error', async () => {
    replies(WITH_SOUND, recorded);
    vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
      return this.getAttribute('src')
        ? Promise.reject(new DOMException('The play() request was interrupted', 'AbortError'))
        : Promise.resolve();
    });
    const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const button = await popup();

    button!.click();
    await flush();

    expect(logged.mock.calls.filter(call => call[0] === 'Error playing pronunciation:')).toEqual([]);
  });

  test('a play that fails for another reason is logged', async () => {
    replies(WITH_SOUND, recorded);
    const failure = new DOMException('Unsupported source', 'NotSupportedError');
    vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockImplementation(function (this: HTMLMediaElement) {
      return this.getAttribute('src') ? Promise.reject(failure) : Promise.resolve();
    });
    const logged = vi.spyOn(console, 'error').mockImplementation(() => undefined);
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
    vi.useFakeTimers();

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
    replies(WITH_SOUND, recorded);
    const realBlob = Response.prototype.blob;
    let releaseFirstBody: (() => void) | null = null;
    vi.spyOn(Response.prototype, 'blob').mockImplementationOnce(function (this: Response) {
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
    replies(WITH_SOUND, recorded);
    vi.spyOn(window.HTMLMediaElement.prototype, 'paused', 'get').mockReturnValue(false);
    await popup();
    await popup();
    const [first, second] = Array.from(document.querySelectorAll<HTMLButtonElement>('.pronounce-button'));
    first.click();
    await flush();
    second.click();
    await flush();
    expect(played).toEqual(['blob:recording-1', 'blob:recording-2']);

    page.translate.hide(first.closest('.translation-span')!);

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
    replies({ article, html: true, pronounce: true }, recorded);

    const button = await popup();

    expect(document.querySelectorAll('.pronounce-button')).toHaveLength(1);
    expect(button!.previousSibling!.previousSibling).toBe(document.querySelector('.wiktionary-word'));
    expect(button!.parentElement!.classList.contains('wiktionary-entry')).toBe(true);
  });

  test('in an LLM or Google popup the play button follows the translation', async () => {
    replies(WITH_SOUND, recorded);

    const button = await popup();

    expect(button!.parentElement!.classList.contains('translation-text')).toBe(true);
    expect(button!.parentElement!.textContent).toBe('Translated text ');
  });
});
