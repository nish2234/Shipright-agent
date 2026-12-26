import { useEffect, useState } from "react";

export function useLocalStorage(key: string, initial: string): [string, (v: string) => void] {
  const [value, setValue] = useState<string>(() => {
    try {
      return window.localStorage.getItem(key) ?? initial;
    } catch {
      return initial;
    }
  });
  useEffect(() => {
    try {
      window.localStorage.setItem(key, value);
    } catch {
      /* storage unavailable (private mode) — keep in memory */
    }
  }, [key, value]);
  return [value, setValue];
}
