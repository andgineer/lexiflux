import { useRouter } from "vue-router";

/** Back to the screen of the app that led here; from anywhere else, `home`. */
export function useLeave(home = "/library"): () => void {
  const router = useRouter();
  return () => {
    const { back } = (history.state ?? {}) as { back?: unknown };
    if (typeof back === "string") router.back();
    else void router.replace(home);
  };
}
