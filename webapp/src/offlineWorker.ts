import { Retry } from "./retry";

/** Sets up offline work. Without the retries one lost request would put it off to the next visit. */
export async function installOfflineWorker(container: ServiceWorkerContainer): Promise<void> {
  const retry = new Retry(install);

  async function install(): Promise<void> {
    try {
      const registration = await container.register("/sw.js");
      if (registration.active || (await installed(registration.installing))) retry.succeeded();
      else retry.later();
    } catch (error) {
      // The browser does not allow it here, for one with a certificate that it does not trust.
      if ((error as Error).name !== "SecurityError") retry.later();
    }
  }

  await install();
}

function installed(worker: ServiceWorker | null): Promise<boolean> {
  return new Promise((resolve) => {
    if (!worker) return resolve(true);
    const check = () => {
      if (worker.state === "redundant") resolve(false);
      else if (worker.state !== "installing" && worker.state !== "parsed") resolve(true);
    };
    worker.addEventListener("statechange", check);
    check();
  });
}
