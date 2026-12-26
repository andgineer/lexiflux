import { computed, reactive, toRef } from "vue";
import { useSaveQueue } from "./saveQueue";
import { useWork } from "./useWork";

interface Refusal {
  message: string;
  fields: Record<string, string>;
}

/**
 * For the screens that save at once: every change is sent, in the order the reader made them, also
 * after one that was refused. `onSent` is called when there are no more, also when the screen is left.
 */
export function useSaves(onSent: () => Promise<void>) {
  const queue = useSaveQueue();
  const work = useWork();
  /** By what was changed; a later change of the same that is saved puts it right. */
  const refusals = reactive(new Map<string, Refusal>());
  let due = 0;
  /** The screen shows what the server has. */
  let isShown = true;

  /** With `unlessRefused` it is not sent after a refusal, but refused with this message. */
  async function save(
    what: string,
    change: () => Promise<unknown>,
    unlessRefused?: string,
  ): Promise<void> {
    if (isShown) refusals.clear();
    isShown = false;
    due++;
    await queue.add(async () => {
      if (unlessRefused && refusals.size) {
        refusals.set(what, { message: unlessRefused, fields: {} });
        return;
      }
      await work.run(change);
      const { message, fields } = { message: work.message.value, fields: work.fields.value };
      if (message || Object.keys(fields).length) refusals.set(what, { message, fields });
      else refusals.delete(what);
    });
    if (--due) return;
    await onSent();
    if (!due) isShown = true;
  }

  const all = computed(() => [...refusals.values()]);
  return {
    saving: toRef(queue, "saving"),
    message: computed(() => [...new Set(all.value.map(({ message }) => message))].join(" ").trim()),
    fields: computed<Record<string, string>>(() =>
      Object.assign({}, ...all.value.map(({ fields }) => fields)),
    ),
    save,
  };
}
