import { defineStore } from "pinia";
import { computed, ref } from "vue";

/** What the settings screens save, one at a time, whatever screen is open meanwhile. */
export const useSaveQueue = defineStore("save-queue", () => {
  const count = ref(0);
  let last: Promise<unknown> = Promise.resolve();

  function add<T>(save: () => Promise<T>): Promise<T> {
    count.value++;
    const own = last.then(save);
    last = own.catch(() => {}).finally(() => count.value--);
    return own;
  }

  /** Before that the server would answer with what is being changed. */
  async function empty(): Promise<void> {
    while (count.value) await last;
  }

  return { saving: computed(() => count.value > 0), add, empty };
});
