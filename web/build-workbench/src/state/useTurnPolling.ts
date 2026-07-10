import { useEffect, useRef, useState } from "react";
import { fetchTask } from "../api/turns.ts";
import type { TaskView } from "../types";
import {
  applyPollFailure,
  applyPollSuccess,
  idlePolling,
  type PollingState,
  startPolling,
} from "./turnPolling.ts";

export function useTurnPolling(rootTurnId: string | null, onTerminal: (task: TaskView) => void): PollingState {
  const [state, setState] = useState<PollingState>(idlePolling);
  const onTerminalRef = useRef(onTerminal);
  const stateRef = useRef<PollingState>(idlePolling);

  useEffect(() => {
    onTerminalRef.current = onTerminal;
  }, [onTerminal]);

  useEffect(() => {
    if (!rootTurnId) {
      setState(idlePolling);
      return undefined;
    }

    let cancelled = false;
    let timer: number | undefined;
    const pollingRootTurnId = rootTurnId;

    const initial = startPolling(pollingRootTurnId);
    stateRef.current = initial;
    setState(initial);

    async function poll() {
      try {
        const task = await fetchTask(pollingRootTurnId);
        if (cancelled) {
          return;
        }
        const next = applyPollSuccess(stateRef.current, task);
        stateRef.current = next;
        setState(next);
        if (next.done) {
          onTerminalRef.current(task);
          return;
        }
      } catch {
        if (cancelled) {
          return;
        }
        const next = applyPollFailure(stateRef.current);
        stateRef.current = next;
        setState(next);
      }
      timer = window.setTimeout(poll, 1500);
    }

    timer = window.setTimeout(poll, 1500);

    return () => {
      cancelled = true;
      if (timer !== undefined) {
        window.clearTimeout(timer);
      }
    };
  }, [rootTurnId]);

  return state;
}
