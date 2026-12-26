type Preference = "locale" | "reader-low-bandwidth";

export function preference(key: Preference) {
  try {
    return localStorage.getItem("pdftrans-" + key);
  } catch {
    return null;
  }
}

export function savePreference(key: Preference, value: string) {
  try {
    localStorage.setItem("pdftrans-" + key, value);
  } catch {
    // Settings still apply to the open workspace with storage disabled.
  }
}
