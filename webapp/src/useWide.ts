import { onScopeDispose, readonly, ref } from "vue";

/** Whether the screen has room for the computer's layout. */
export function useWide() {
  const query = matchMedia("(min-width: 800px)");
  const wide = ref(query.matches);
  const update = () => {
    wide.value = query.matches;
  };
  query.addEventListener("change", update);
  onScopeDispose(() => query.removeEventListener("change", update));
  return readonly(wide);
}
