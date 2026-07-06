import { useEffect, useRef, useState } from "react";
import { fetchTurn } from "../api/turns.ts";
import type { TurnView } from "../types";
import {
  applyPollFailure,
  applyPollSuccess,
  idlePolling,
  type PollingState,
  startPolling,
} from "./turnPolling.ts";

export function useTurnPolling(turnId: string | null, onTerminal: (turn: TurnView) => void): PollingState {
  const [state, setState] = useState<PollingState>(idlePolling);
  const onTerminalRef = useRef(onTerminal);
  const stateRef = useRef<PollingState>(idlePolling);

  useEffect(() => {
    onTerminalRef.current = onTerminal;
  }, [onTerminal]);

  useEffect(() => {
    if (!turnId) {
      setState(idlePolling);
      return undefined;
    }

    let cancelled = false;
    let timer: number | undefined;
    const pollingTurnId = turnId;

    const initial = startPolling(pollingTurnId);
    stateRef.current = initial;
    setState(initial);

    async function poll() {
      try {
        const turn = await fetchTurn(pollingTurnId);
        if (cancelled) {
          return;
        }
        const next = applyPollSuccess(stateRef.current, turn);
        stateRef.current = next;
        setState(next);
        if (next.done) {
          onTerminalRef.current(turn);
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
  }, [turnId]);

  return state;
}
