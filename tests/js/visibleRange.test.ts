import { viewport } from '../../lexiflux/viewport/viewport';

interface Box { top: number; bottom: number; left?: number; right?: number }

function place(element: HTMLElement, box: Box): void {
  const left = box.left ?? 0;
  const right = box.right ?? 50;
  Object.defineProperty(element, 'getBoundingClientRect', {
    configurable: true,
    value: () => ({
      top: box.top, bottom: box.bottom, left, right,
      width: right - left, height: box.bottom - box.top, x: left, y: box.top, toJSON: () => undefined,
    }),
  });
}

function placeWords(boxes: Box[]): void {
  boxes.forEach((box, index) => place(document.getElementById(`word-${index}`) as HTMLElement, box));
}

let sidebar: HTMLElement | null = null;

beforeEach(() => {
  viewport.bookPageScroller = viewport.getBookPageScroller();
  place(viewport.bookPageScroller, { top: 0, bottom: 60, left: 0, right: 100 });
});

afterEach(() => {
  sidebar?.remove();
  sidebar = null;
});

describe('visible range', () => {
  test('is the first and last words wholly inside the text area; words cut by an edge are not visible', () => {
    placeWords([
      { top: -15, bottom: 5 },
      { top: 5, bottom: 25 },
      { top: 25, bottom: 45 },
      { top: 45, bottom: 65 },
      { top: 65, bottom: 85 },
    ]);
    expect(viewport.visibleRange()).toEqual({ first: 1, last: 2 });
  });

  test('a word hidden under the sidebar is not visible', () => {
    sidebar = document.createElement('div');
    sidebar.id = 'lexical-panel';
    document.body.appendChild(sidebar);
    place(sidebar, { top: 0, bottom: 60, left: 60, right: 100 });
    placeWords([
      { top: 5, bottom: 25, left: 60, right: 90 },
      { top: 5, bottom: 25, left: 0, right: 40 },
      { top: 25, bottom: 45, left: 0, right: 40 },
      { top: 25, bottom: 45, left: 70, right: 95 },
      { top: 65, bottom: 85 },
    ]);
    expect(viewport.visibleRange()).toEqual({ first: 1, last: 2 });
  });

  test('a word beyond the window is not visible even inside the scroller', () => {
    place(viewport.bookPageScroller, { top: 0, bottom: window.innerHeight + 100, left: 0, right: 100 });
    const below = window.innerHeight + 10;
    placeWords([
      { top: 5, bottom: 25 },
      { top: 25, bottom: 45 },
      { top: below, bottom: below + 20 },
      { top: below + 20, bottom: below + 40 },
      { top: below + 40, bottom: below + 60 },
    ]);
    expect(viewport.visibleRange()).toEqual({ first: 0, last: 1 });
  });

  test('with no word wholly visible there is no visible range', () => {
    placeWords([
      { top: -40, bottom: -20 },
      { top: -20, bottom: 0 },
      { top: 50, bottom: 70 },
      { top: 70, bottom: 90 },
      { top: 90, bottom: 110 },
    ]);
    expect(viewport.visibleRange()).toBeNull();
  });
});
