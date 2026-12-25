import { watch } from "vue";
import { send } from "../api";
import { useSession } from "../stores/session";
import { type Connection, pause } from "./connection";

const TRY_AGAIN_MS = 5_000;

export function useConnection(): Connection {
  const session = useSession();
  return {
    online: () => session.online,
    send: (url, init) => session.request(() => send(url, init)),
    async returned(signal) {
      let stop = () => {};
      const back = new Promise<void>((resolve) => {
        stop = watch(
          () => session.online,
          (online) => online && resolve(),
        );
      });
      await Promise.race([back, pause(TRY_AGAIN_MS, signal)]).finally(stop);
    },
  };
}
