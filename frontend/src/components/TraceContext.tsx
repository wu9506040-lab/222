import { createContext, useCallback, useContext, useState, type ReactNode } from 'react';

interface TraceContextValue {
  activeRef: string | null;
  history: string[];
  openTrace: (ref: string) => void;
  drillTrace: (ref: string) => void;
  popTrace: () => void;
  closeTrace: () => void;
}

const NOOP_TRACE: TraceContextValue = {
  activeRef: null,
  history: [],
  openTrace: () => {},
  drillTrace: () => {},
  popTrace: () => {},
  closeTrace: () => {},
};

const TraceContext = createContext<TraceContextValue>(NOOP_TRACE);

export function TraceProvider({ children }: { children: ReactNode }) {
  const [history, setHistory] = useState<string[]>([]);

  const openTrace = useCallback((ref: string) => {
    const clean = ref.trim();
    if (!clean) return;
    setHistory([clean]);
  }, []);

  const drillTrace = useCallback((ref: string) => {
    const clean = ref.trim();
    if (!clean) return;
    setHistory((prev) => (prev[prev.length - 1] === clean ? prev : [...prev, clean]));
  }, []);

  const popTrace = useCallback(() => {
    setHistory((prev) => (prev.length > 1 ? prev.slice(0, -1) : []));
  }, []);

  const closeTrace = useCallback(() => {
    setHistory([]);
  }, []);

  const activeRef = history.length > 0 ? history[history.length - 1] : null;

  return (
    <TraceContext.Provider value={{ activeRef, history, openTrace, drillTrace, popTrace, closeTrace }}>
      {children}
    </TraceContext.Provider>
  );
}

export function useTrace(): TraceContextValue {
  return useContext(TraceContext);
}
