import { useCallback, useEffect, useRef, useState } from "react";

/** Load data with a function; re-runs when deps change. Returns { data, error, loading, reload }. */
export function useAsync(load, deps) {
  const [state, setState] = useState({ data: null, error: null, loading: true });
  const latest = useRef(0);

  const reload = useCallback(() => {
    const call = ++latest.current;
    setState((s) => ({ ...s, loading: true, error: null }));
    return load()
      .then((data) => call === latest.current && setState({ data, error: null, loading: false }))
      .catch((error) => call === latest.current && setState((s) => ({ ...s, error, loading: false })));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  useEffect(() => {
    reload();
  }, [reload]);

  return { ...state, reload };
}
