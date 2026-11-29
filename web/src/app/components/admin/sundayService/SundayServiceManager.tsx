"use client";

import Link from "next/link";
import { SundayPrayerSection } from "./SundayPrayerSection";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  createSundayService,
  deleteSundayService,
  fetchSundayResources,
  fetchSundayServices,
  fetchScriptureBooks,
  generateSundayServicePpt,
  downloadFinalSundayServicePpt,
  uploadFinalSundayServicePpt,
  sendSundayServiceEmail,
  updateSundayService,
  updateSundayServiceEmailBody,
  fetchSundayServiceEmailBody,
} from "@/app/admin/sunday-service/api";
import { SundaySongPicker } from "@/app/components/admin/sundayService/SundaySongPicker";
import { SundayPresenterFolder } from "@/app/components/admin/sundayService/SundayPresenterFolder";
import {
  SUNDAY_WORKER_ROLE_OPTIONS,
  SundayServiceEntry,
  SundayServiceResources,
  SundaySong,
  SundayWorker,
  SundayWorkerRole,
  UnavailableDateRange,
  ScriptureBook,
} from "@/app/types/sundayService";

interface ScriptureSelection {
  book: string;
  chapter: string;
  start: string;
  end: string;
}

const createEmptyScriptureSelection = (): ScriptureSelection => ({
  book: "",
  chapter: "",
  start: "",
  end: "",
});

const MIN_SCRIPTURE_READERS = 3;

const ensureReaderSlots = (values?: string[] | null): string[] => {
  const slots = Array.isArray(values) ? [...values] : [];
  while (slots.length < MIN_SCRIPTURE_READERS) {
    slots.push("");
  }
  return slots;
};

interface FormState {
  date: string;
  presider: string;
  worshipLeader: string;
  pianist: string;
  technicalSupport: string;
  hymn: string;
  hymnNotes: string;
  responseHymnNotes: string;
  hymnYoutubeUrl: string;
  responseHymnYoutubeUrl: string;
  responseHymn: string;
  scriptures: ScriptureSelection[];
  scriptureReaders: string[];
  sermonSpeaker: string;
  sermonTitle: string;
  announcementsMarkdown: string;
  healthPrayerMarkdown: string;
  donationAmount: string;
  holdHolyCommunion: boolean;
}

function createEmptyForm(): FormState {
  return {
    date: "",
    presider: "",
    worshipLeader: "",
    pianist: "",
    technicalSupport: "",
    hymn: "",
    hymnNotes: "",
    responseHymnNotes: "",
    hymnYoutubeUrl: "",
    responseHymnYoutubeUrl: "",
    responseHymn: "",
    scriptures: [createEmptyScriptureSelection()],
    scriptureReaders: ensureReaderSlots(),
    sermonSpeaker: "",
    sermonTitle: "",
    announcementsMarkdown: "",
    healthPrayerMarkdown: "",
    donationAmount: "",
    holdHolyCommunion: false,
  };
}

function isFirstSundayOfMonth(value: string): boolean {
  if (!value) {
    return false;
  }
  const [yearText, monthText, dayText] = value.split("-");
  const year = Number.parseInt(yearText ?? "", 10);
  const month = Number.parseInt(monthText ?? "", 10);
  const day = Number.parseInt(dayText ?? "", 10);
  if (
    Number.isNaN(year) ||
    Number.isNaN(month) ||
    Number.isNaN(day) ||
    month < 1 ||
    month > 12 ||
    day < 1 ||
    day > 31
  ) {
    return false;
  }
  const date = new Date(Date.UTC(year, month - 1, day));
  const dayOfWeek = date.getUTCDay();
  const dayOfMonth = date.getUTCDate();
  return dayOfWeek === 0 && dayOfMonth <= 7;
}

function parseScriptureSlug(value: string | null | undefined): ScriptureSelection {
  if (!value) {
    return createEmptyScriptureSelection();
  }
  const trimmed = value.trim().replace(/^scripture-/, "");
  if (!trimmed) {
    return createEmptyScriptureSelection();
  }
  const parts = trimmed.split("-");
  if (parts.length < 3) {
    return createEmptyScriptureSelection();
  }
  const [book, chapter, start, maybeEnd] = parts;
  return {
    book: book ?? "",
    chapter: chapter ?? "",
    start: start ?? "",
    end: maybeEnd ?? start ?? "",
  };
}

function parseScriptureValues(values: string[] | null | undefined): ScriptureSelection[] {
  if (!values || values.length === 0) {
    return [createEmptyScriptureSelection()];
  }
  const parsed = values
    .map((value) => parseScriptureSlug(value))
    .filter((selection) => selection.book || selection.chapter || selection.start || selection.end);
  return parsed.length > 0 ? parsed : [createEmptyScriptureSelection()];
}

function composeScriptureSlug(selection: ScriptureSelection): string | null {
  const book = selection.book.trim();
  const chapter = selection.chapter.trim();
  const start = selection.start.trim();
  const end = selection.end.trim();
  if (!book || !chapter || !start) {
    return null;
  }
  const chapterNum = Number.parseInt(chapter, 10);
  const startNum = Number.parseInt(start, 10);
  const endNum = end ? Number.parseInt(end, 10) : startNum;
  if (Number.isNaN(chapterNum) || Number.isNaN(startNum) || Number.isNaN(endNum)) {
    return null;
  }
  const normalizedEnd = Math.max(startNum, endNum);
  return `${book}-${chapterNum}-${startNum}-${normalizedEnd}`;
}

function composeScriptureValues(selections: ScriptureSelection[]): string[] {
  const slugs: string[] = [];
  const seen = new Set<string>();
  selections.forEach((selection) => {
    const slug = composeScriptureSlug(selection);
    if (slug && !seen.has(slug)) {
      slugs.push(slug);
      seen.add(slug);
    }
  });
  return slugs;
}

const getWorkerUnavailableRanges = (worker: SundayWorker): UnavailableDateRange[] => {
  if (worker.unavailableRanges && worker.unavailableRanges.length > 0) {
    return worker.unavailableRanges;
  }
  const legacy = (worker as { unavailableDates?: string[] }).unavailableDates;
  if (legacy && legacy.length > 0) {
    return legacy
      .map((value) => (typeof value === "string" ? value.trim() : ""))
      .filter((value): value is string => value.length > 0)
      .map((value) => ({ startDate: value, endDate: value }));
  }
  return [];
};

const isRangeActiveOnDate = (range: UnavailableDateRange, date: string): boolean => {
  const target = date.trim();
  if (!target) {
    return false;
  }
  return range.startDate <= target && target <= range.endDate;
};

const isWorkerUnavailableOnDate = (worker: SundayWorker, date: string): boolean => {
  return getWorkerUnavailableRanges(worker).some((range) => isRangeActiveOnDate(range, date));
};

const getWorkerPreferredRoles = (worker: SundayWorker): SundayWorkerRole[] => {
  const legacy = worker as {
    preferred_roles?: SundayWorkerRole[] | SundayWorkerRole | null;
    preferredRole?: SundayWorkerRole | null;
    preferred_role?: SundayWorkerRole | null;
  };
  const raw =
    worker.preferredRoles ??
    legacy.preferred_roles ??
    legacy.preferredRole ??
    legacy.preferred_role ??
    [];
  const values = Array.isArray(raw) ? raw : raw ? [raw] : [];
  return SUNDAY_WORKER_ROLE_OPTIONS.filter((role) => values.includes(role));
};

const workerSupportsRole = (worker: SundayWorker, role: SundayWorkerRole): boolean =>
  getWorkerPreferredRoles(worker).includes(role);

const WORKER_ROLE_FIELD_MAP = {
  presider: "司會",
  worshipLeader: "領詩",
  pianist: "司琴",
  sermonSpeaker: "證道講員",
} satisfies Record<"presider" | "worshipLeader" | "pianist" | "sermonSpeaker", SundayWorkerRole>;

const parseServiceDateValue = (value: string | null | undefined): number | null => {
  if (!value) {
    return null;
  }
  const trimmed = value.trim();
  if (!trimmed) {
    return null;
  }
  const parts = trimmed.split(/[-/]/);
  if (parts.length !== 3) {
    return null;
  }
  let year: number;
  let month: number;
  let day: number;
  const [first, second, third] = parts;
  if (first.length === 4) {
    year = Number.parseInt(first, 10);
    month = Number.parseInt(second, 10);
    day = Number.parseInt(third, 10);
  } else if (third.length === 4) {
    year = Number.parseInt(third, 10);
    month = Number.parseInt(first, 10);
    day = Number.parseInt(second, 10);
  } else {
    return null;
  }
  if (
    Number.isNaN(year) ||
    Number.isNaN(month) ||
    Number.isNaN(day) ||
    month < 1 ||
    month > 12 ||
    day < 1 ||
    day > 31
  ) {
    return null;
  }
  return Date.UTC(year, month - 1, day);
};

function toForm(entry: SundayServiceEntry | null): FormState {
  if (!entry) {
    return createEmptyForm();
  }
  const base = createEmptyForm();
  const rawHold =
    entry.holdHolyCommunion ??
    (entry as { hold_holy_communion?: boolean | null }).hold_holy_communion ??
    null;
  return {
    ...base,
    date: entry.date ?? "",
    presider: entry.presider ?? "",
    worshipLeader: entry.worshipLeader ?? "",
    pianist: entry.pianist ?? "",
    technicalSupport: entry.technicalSupport ?? "",
    hymn: entry.hymn ?? "",
    hymnNotes: entry.hymnNotes ?? "",
    responseHymnNotes: entry.responseHymnNotes ?? "",
    hymnYoutubeUrl: entry.hymnYoutubeUrl ?? "",
    responseHymnYoutubeUrl: entry.responseHymnYoutubeUrl ?? "",
    responseHymn: entry.responseHymn ?? "",
    scriptures: parseScriptureValues(entry.scripture ?? null),
    scriptureReaders: ensureReaderSlots(entry.scriptureReaders ?? []),
    sermonSpeaker: entry.sermonSpeaker ?? "",
    sermonTitle: entry.sermonTitle ?? "",
    announcementsMarkdown: entry.announcementsMarkdown ?? "",
    healthPrayerMarkdown: entry.health_prayer_markdown ?? "",
    donationAmount:
      entry.donationAmount != null && Number.isFinite(entry.donationAmount)
        ? String(entry.donationAmount)
        : "",
    holdHolyCommunion:
      rawHold ?? (entry.date ? isFirstSundayOfMonth(entry.date) : base.holdHolyCommunion),
  };
}

function fromForm(form: FormState): SundayServiceEntry {
  const optional = (value: string): string | null => {
    const trimmed = value.trim();
    return trimmed ? trimmed : null;
  };
  const scriptureSelections = composeScriptureValues(form.scriptures);
  return {
    date: form.date,
    presider: optional(form.presider),
    worshipLeader: optional(form.worshipLeader),
    pianist: optional(form.pianist),
    technicalSupport: optional(form.technicalSupport),
    hymn: optional(form.hymn),
    hymnNotes: optional(form.hymnNotes),
    responseHymnNotes: optional(form.responseHymnNotes),
    hymnYoutubeUrl: optional(form.hymnYoutubeUrl),
    responseHymnYoutubeUrl: optional(form.responseHymnYoutubeUrl),
    responseHymn: optional(form.responseHymn),
    scripture: scriptureSelections,
    scriptureReaders: form.scriptureReaders
      .map((value) => value.trim())
      .filter((value) => value.length > 0),
    sermonSpeaker: optional(form.sermonSpeaker),
    sermonTitle: optional(form.sermonTitle),
    announcementsMarkdown: form.announcementsMarkdown.trim(),
    health_prayer_markdown: form.healthPrayerMarkdown.trim(),
    donationAmount: parseDonationInput(form.donationAmount),
    holdHolyCommunion: form.holdHolyCommunion,
  };
}

function parseDonationInput(value: string): number | null {
  const trimmed = value.trim();
  if (!trimmed) {
    return null;
  }
  const normalized = trimmed.replace(/[$,]/g, "");
  if (!normalized) {
    return null;
  }
  const parsed = Number.parseFloat(normalized);
  if (!Number.isFinite(parsed)) {
    return null;
  }
  return Math.round(parsed * 100) / 100;
}

function validateScripture(form: FormState): string | null {
  const processed = form.scriptures.map((selection) => ({
    book: selection.book.trim(),
    chapter: selection.chapter.trim(),
    start: selection.start.trim(),
    end: selection.end.trim(),
  }));

  const filled = processed.filter(
    (selection) => selection.book || selection.chapter || selection.start || selection.end,
  );

  if (filled.length === 0) {
    return null;
  }

  for (let index = 0; index < filled.length; index += 1) {
    const selection = filled[index];
    const prefix = `第 ${index + 1} 段`;
    if (!selection.book) {
      return `${prefix}：請選擇經文書卷`;
    }
    const chapter = Number.parseInt(selection.chapter, 10);
    if (Number.isNaN(chapter) || chapter <= 0) {
      return `${prefix}：章節須為正整數`;
    }
    const start = Number.parseInt(selection.start, 10);
    if (Number.isNaN(start) || start <= 0) {
      return `${prefix}：起始經文須為正整數`;
    }
    const effectiveEnd = selection.end || selection.start;
    const end = Number.parseInt(effectiveEnd, 10);
    if (Number.isNaN(end) || end <= 0) {
      return `${prefix}：結束經文須為正整數`;
    }
    if (end < start) {
      return `${prefix}：結束經文須大於或等於起始經文`;
    }
  }
  return null;
}

function formatScriptureDisplay(
  value: string[] | null | undefined,
  lookup: Map<string, string>,
): string[] {
  if (!value || value.length === 0) {
    return [];
  }
  return value
    .map((item) => parseScriptureSlug(item))
    .filter((selection) => selection.book && selection.chapter && selection.start)
    .map((selection) => {
      const name = lookup.get(selection.book) ?? selection.book.toUpperCase();
      const hasRange = selection.end && selection.end !== selection.start;
      const range = hasRange ? `${selection.start}-${selection.end}` : selection.start;
      return `${name} ${selection.chapter}:${range}`;
    });
}

function dallasToday(): string {
  return new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/Chicago", year: "numeric", month: "2-digit", day: "2-digit",
  }).format(new Date());
}

export function SundayServiceManager({ view = "upcoming" }: { view?: "upcoming" | "history" }) {
  const [today, setToday] = useState(dallasToday);
  useEffect(() => {
    const timer = window.setInterval(() => setToday(dallasToday()), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  const [services, setServices] = useState<SundayServiceEntry[]>([]);
  const [resources, setResources] = useState<SundayServiceResources>({ workers: [], songs: [] });
  const [scriptureBooks, setScriptureBooks] = useState<ScriptureBook[]>([]);
  const [status, setStatus] = useState<"idle" | "loading" | "ready" | "error">("idle");
  const [form, setForm] = useState<FormState>(createEmptyForm());
  const [editingDate, setEditingDate] = useState<string | null>(null);
  const [originalScripture, setOriginalScripture] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pptGenerating, setPptGenerating] = useState<string | null>(null);
  const [pptResult, setPptResult] = useState<{ date: string; message: string; failed: boolean; cloudPending?: boolean } | null>(null);
  const [finalPptUploading, setFinalPptUploading] = useState(false);
  const [finalPptDownloading, setFinalPptDownloading] = useState<string | null>(null);
  const [emailSending, setEmailSending] = useState<string | null>(null);
  const [emailBodyHtml, setEmailBodyHtml] = useState("");
  const [emailBodySaving, setEmailBodySaving] = useState(false);
  const [emailBodyLoading, setEmailBodyLoading] = useState(false);
  const [emailBodyError, setEmailBodyError] = useState<string | null>(null);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const finalPptInputRef = useRef<HTMLInputElement | null>(null);
  const emailEditorRef = useRef<HTMLDivElement | null>(null);

  const bookNameMap = useMemo(
    () => new Map(scriptureBooks.map((book) => [book.slug, book.name])),
    [scriptureBooks],
  );

  const resolveBookOptions = useCallback(
    (current: string) => {
      if (!current) {
        return scriptureBooks;
      }
      if (scriptureBooks.some((book) => book.slug === current)) {
        return scriptureBooks;
      }
      return [...scriptureBooks, { slug: current, name: current }];
    },
    [scriptureBooks],
  );

  const loadResources = useCallback(async () => {
    try {
      const data = await fetchSundayResources();
      setResources(data);
    } catch (err) {
      const message = err instanceof Error ? err.message : "載入同工與詩歌清單失敗";
      setError(message);
    }
  }, []);



  useEffect(() => {
    if (editingDate) {
      return;
    }
    if (services.length === 0) {
      return;
    }
    const latest = services[0];
    const previousAnnouncements = latest.announcementsMarkdown ?? "";
    setForm((prev) => {
      const next: Partial<FormState> = {};
      let changed = false;

      if (!prev.announcementsMarkdown.trim()) {
        if (prev.announcementsMarkdown !== previousAnnouncements) {
          next.announcementsMarkdown = previousAnnouncements;
          changed = true;
        }
      }

      return changed ? { ...prev, ...next } : prev;
    });
  }, [editingDate, services]);

  const loadServices = useCallback(
    async (opts?: { preserveForm?: boolean }) => {
      try {
        const data = await fetchSundayServices();
        setServices(data);
        if (opts?.preserveForm && editingDate) {
          const latest = data.find((entry) => entry.date === editingDate);
          if (latest) {
            setForm(toForm(latest));
            setOriginalScripture(latest.scripture ?? []);
          }
        }
      } catch (err) {
        const message = err instanceof Error ? err.message : "載入主日服事資訊失敗";
        setError(message);
        setStatus((prev) => (prev === "idle" ? "error" : prev));
      }
    },
    [editingDate],
  );

  const initialize = useCallback(async () => {
    setStatus("loading");
    setError(null);
    try {
      const [serviceData, resourceData, bookData] = await Promise.all([
        fetchSundayServices(),
        fetchSundayResources(),
        fetchScriptureBooks(),
      ]);
      setServices(serviceData);
      setResources(resourceData);
      setScriptureBooks(bookData);
      setStatus("ready");
    } catch (err) {
      const message = err instanceof Error ? err.message : "載入主日服事資料失敗";
      setError(message);
      setStatus("error");
    }
  }, []);

  useEffect(() => {
    if (status === "idle") {
      initialize().catch(() => {});
    }
  }, [status, initialize]);

  const songPickerSongs = useMemo(() => {
    const hymnalSongs = resources.songs
      .filter((song) => song.source === "hymnal")
      .sort((a, b) => {
        const aIndex = a.hymnalIndex ?? Number.MAX_SAFE_INTEGER;
        const bIndex = b.hymnalIndex ?? Number.MAX_SAFE_INTEGER;
        if (aIndex !== bIndex) {
          return aIndex - bIndex;
        }
        return a.title.localeCompare(b.title, "zh-Hant");
      });
    const customSongs = resources.songs
      .filter((song) => song.source !== "hymnal")
      .sort((a, b) => a.title.localeCompare(b.title, "zh-Hant"));
    return [...hymnalSongs, ...customSongs];
  }, [resources.songs]);

  const recentlyEnteredSongs = useMemo(
    () => [...resources.songs.slice(-2)].reverse(),
    [resources.songs],
  );

  const currentService = useMemo(() => {
    if (!editingDate) {
      return null;
    }
    return services.find((entry) => entry.date === editingDate) ?? null;
  }, [services, editingDate]);

  useEffect(() => {
    if (!editingDate || !currentService?.finalPptFilename) {
      setEmailBodyHtml("");
      setEmailBodyError(null);
      setEmailBodyLoading(false);
      return;
    }
    let cancelled = false;
    setEmailBodyLoading(true);
    setEmailBodyError(null);
    const initialHtml = currentService.emailBodyHtml ?? "";
    setEmailBodyHtml(initialHtml);
    const targetDate = editingDate;
    fetchSundayServiceEmailBody(targetDate)
      .then((result) => {
        if (cancelled) {
          return;
        }
        setEmailBodyHtml(result.html ?? "");
      })
      .catch((err) => {
        if (cancelled) {
          return;
        }
        const message = err instanceof Error ? err.message : "載入 email 內容失敗";
        setEmailBodyError(message);
      })
      .finally(() => {
        if (!cancelled) {
          setEmailBodyLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [editingDate, currentService?.finalPptFilename]);

  useEffect(() => {
    const editor = emailEditorRef.current;
    if (!editor) {
      return;
    }
    const normalized = emailBodyHtml || "";
    if (editor.innerHTML !== normalized) {
      editor.innerHTML = normalized;
    }
  }, [emailBodyHtml]);

  const visibleServices = useMemo(() => {
    const cutoff = parseServiceDateValue(today)!;
    return services.filter((entry) => {
      const timestamp = parseServiceDateValue(entry.date);
      return view === "history" ? timestamp === null || timestamp < cutoff : timestamp !== null && timestamp >= cutoff;
    }).sort((a, b) => {
      const delta = (parseServiceDateValue(a.date) ?? 0) - (parseServiceDateValue(b.date) ?? 0);
      return view === "history" ? -delta : delta;
    });
  }, [services, today, view]);

  const upcomingServiceDate = view === "upcoming" ? visibleServices[0]?.date ?? null : null;

  const workersByName = useMemo(() => {
    const map = new Map<string, SundayWorker>();
    resources.workers.forEach((worker) => {
      map.set(worker.name, worker);
    });
    return map;
  }, [resources.workers]);

  const unavailableWorkerNames = useMemo(() => {
    const date = form.date?.trim();
    if (!date) {
      return new Set<string>();
    }
    const set = new Set<string>();
    resources.workers.forEach((worker) => {
      if (isWorkerUnavailableOnDate(worker, date)) {
        set.add(worker.name);
      }
    });
    return set;
  }, [resources.workers, form.date]);

  const displayLabel = (name: string | null | undefined) => name ? resources.displayLabels?.[name] ?? name : "-";

  const workerOptionLabel = (name: string): string => {
    const worker = workersByName.get(name);
    const ranges = worker ? getWorkerUnavailableRanges(worker)
      .filter((range) => isRangeActiveOnDate(range, form.date)) : [];
    return ranges.length > 0
      ? `${displayLabel(name)}（外出：${ranges.map((range) => `${range.startDate} 至 ${range.endDate}`).join("、")}）`
      : displayLabel(name);
  };

  const unavailableAssignments = Array.from(new Set([
    form.presider, form.worshipLeader, form.pianist, form.technicalSupport, form.sermonSpeaker, ...form.scriptureReaders,
  ].filter((name) => name && unavailableWorkerNames.has(name))));

  const roleFilteredWorkerOptions = useMemo(() => {
    const options = new Map<SundayWorkerRole, string[]>();
    SUNDAY_WORKER_ROLE_OPTIONS.forEach((role) => {
      const names = resources.workers
        .filter((worker) => workerSupportsRole(worker, role))
        .map((worker) => worker.name.trim())
        .filter((name) => name.length > 0);
      options.set(role, names);
    });
    return options;
  }, [resources.workers]);

  const presiderOptions = roleFilteredWorkerOptions.get(WORKER_ROLE_FIELD_MAP.presider) ?? [];
  const worshipLeaderOptions = roleFilteredWorkerOptions.get(WORKER_ROLE_FIELD_MAP.worshipLeader) ?? [];
  const pianistOptions = roleFilteredWorkerOptions.get(WORKER_ROLE_FIELD_MAP.pianist) ?? [];
  const technicalSupportOptions = Array.from(new Set([
    ...(resources.technicalSupportOrder ?? []).filter((name) => workersByName.has(name)),
    ...(roleFilteredWorkerOptions.get("後台") ?? []),
  ]));
  const sermonSpeakerOptions = roleFilteredWorkerOptions.get(WORKER_ROLE_FIELD_MAP.sermonSpeaker) ?? [];
  const readerOptions = roleFilteredWorkerOptions.get("讀經經文") ?? [];

  // Retain a saved value without making a retired worker a dropdown choice.
  const savedAssignmentOption = (value: string, names: string[]) =>
    value && !names.includes(value) ? (
      <option value={value} hidden disabled>{displayLabel(value)}</option>
    ) : null;

  const handleInputChange = (field: keyof FormState) =>
    (event: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement>) => {
      const value = event.target.value;
      setForm((prev) => {
        if (field === "date") {
          const shouldHoldHolyCommunion = isFirstSundayOfMonth(value);
          return { ...prev, date: value, holdHolyCommunion: shouldHoldHolyCommunion };
        }
        return { ...prev, [field]: value };
      });
    };

  const handleCheckboxChange = (field: keyof FormState) =>
    (event: React.ChangeEvent<HTMLInputElement>) => {
      const checked = event.target.checked;
      setForm((prev) => ({ ...prev, [field]: checked }));
    };

  const handleScriptureFieldChange =
    (index: number, field: keyof ScriptureSelection) =>
    (event: React.ChangeEvent<HTMLInputElement | HTMLSelectElement>) => {
      const value = event.target.value;
      setForm((prev) => {
        const updated = prev.scriptures.map((selection, idx) =>
          idx === index ? { ...selection, [field]: value } : selection,
        );
        return { ...prev, scriptures: updated };
      });
    };

  const handleScriptureReaderChange = (index: number) =>
    (event: React.ChangeEvent<HTMLSelectElement>) => {
      const value = event.target.value;
      setForm((prev) => {
        const updated = prev.scriptureReaders.map((reader, idx) =>
          idx === index ? value : reader,
        );
        return { ...prev, scriptureReaders: updated };
      });
    };

  const addScriptureReader = () => {
    setForm((prev) => ({ ...prev, scriptureReaders: [...prev.scriptureReaders, ""] }));
  };

  const removeScriptureReader = (index: number) => {
    setForm((prev) => {
      if (prev.scriptureReaders.length <= MIN_SCRIPTURE_READERS) {
        return prev;
      }
      const nextReaders = prev.scriptureReaders.filter((_, idx) => idx !== index);
      return { ...prev, scriptureReaders: nextReaders };
    });
  };

  const addScriptureSelection = () => {
    setForm((prev) => {
      const next = createEmptyScriptureSelection();
      return { ...prev, scriptures: [...prev.scriptures, next] };
    });
  };

  const removeScriptureSelection = (index: number) => {
    setForm((prev) => {
      const updated = prev.scriptures.filter((_, idx) => idx !== index);
      return { ...prev, scriptures: updated.length ? updated : [createEmptyScriptureSelection()] };
    });
  };

  const handleStartCreate = () => {
    resetForm();
    setShowCreateForm(true);
    setFeedback(null);
    setError(null);
  };

  const resetForm = () => {
    const base = createEmptyForm();
    setForm(base);
    setOriginalScripture([]);
    setEditingDate(null);
  };

  const handleCancelEdit = () => {
    resetForm();
    setShowCreateForm(false);
  };

  const handleEdit = (entry: SundayServiceEntry) => {
    setPptResult(null);
    setShowCreateForm(false);
    setEditingDate(entry.date);
    const next = toForm(entry);
    setForm(next);
    setOriginalScripture(entry.scripture ?? []);
    setFeedback(null);
    setError(null);
  };

  const handleSubmit = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!form.date) {
      setError("請選擇主日日期");
      return;
    }
    const scriptureError = validateScripture(form);
    if (scriptureError) {
      setError(scriptureError);
      return;
    }
    const serviceDate = form.date.trim();
    const conflicts: string[] = [];
    const checkAvailability = (value: string | null | undefined, label: string) => {
      if (!value) {
        return;
      }
      const worker = workersByName.get(value);
      if (worker && isWorkerUnavailableOnDate(worker, serviceDate)) {
        conflicts.push(`${label}：${value}`);
      }
    };
    checkAvailability(form.presider, "司會");
    checkAvailability(form.worshipLeader, "領詩");
    checkAvailability(form.pianist, "司琴");
    checkAvailability(form.technicalSupport, "後台");
    checkAvailability(form.sermonSpeaker, "證道");
    form.scriptureReaders.forEach((reader, index) => {
      checkAvailability(reader, `讀經同工${index + 1}`);
    });
    if (conflicts.length > 0) {
      setError(`以下同工於 ${serviceDate} 無法服事：${conflicts.join("、")}`);
      return;
    }
    setSaving(true);
    setFeedback(null);
    setError(null);
    const payload = fromForm(form);
    try {
      if (editingDate) {
        const originalFormValue = composeScriptureValues(parseScriptureValues(originalScripture));
        if (JSON.stringify(payload.scripture) === JSON.stringify(originalFormValue)) {
          payload.scripture = originalScripture;
        }
        await updateSundayService(editingDate, payload, originalScripture);
        setFeedback("已更新主日服事資訊");
      } else {
        const created = await createSundayService(payload);
        setOriginalScripture(created.scripture ?? []);
        setFeedback("已新增主日服事資訊");
        setEditingDate(payload.date);
      }
      await loadServices({ preserveForm: true });
      await loadResources();
    } catch (err) {
      const message = err instanceof Error ? err.message : "儲存失敗";
      setError(message);
    } finally {
      setSaving(false);
    }
  };

  const handleDelete = async (date: string) => {
    if (!window.confirm(`確定要刪除 ${date} 的主日服事資訊嗎？`)) {
      return;
    }
    setSaving(true);
    setFeedback(null);
    setError(null);
    try {
      await deleteSundayService(date);
      setFeedback("已刪除主日服事資訊");
      if (editingDate === date) {
        resetForm();
        setShowCreateForm(false);
      }
      await loadServices();
    } catch (err) {
      const message = err instanceof Error ? err.message : "刪除失敗";
      setError(message);
    } finally {
      setSaving(false);
    }
  };

  const handleGeneratePpt = async (date: string) => {
    setPptResult(null);
    setPptGenerating(date);
    setFeedback(null);
    setError(null);
    try {
      const { blob, missing, cloudPending } = await generateSundayServicePpt(date);
      if (blob.size === 0) {
        throw new Error("產生的檔案內容為空");
      }
      const safeDate = date.replace(/[\\/:*?"<>|]/g, "-");
      const fileName = `${safeDate || "主日服事"}_主日敬拜.pptx`;
      const url = window.URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = fileName;
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      window.URL.revokeObjectURL(url);
      const notice = missing.length ? ` 可先檢查版面，資料尚缺 ${missing.join("、")}。` : "";
      const syncNotice = cloudPending ? " OneDrive 暫時無法更新；下載檔已保留，雲端及 Presenter 尚未更新。請稍後重試，或修改後上傳最終 PPT。" : "";
      setPptResult({ date, message: `已生成 ${fileName}，已要求瀏覽器下載。${notice}${syncNotice}`, failed: false, cloudPending });
    } catch (err) {
      const message = err instanceof Error ? err.message : "生成 PPT 失敗，沒有下載檔案，請稍後重試。";
      setPptResult({ date, message, failed: true });
    } finally {
      setPptGenerating(null);
    }
  };

  const handleFinalPptUpload = async (file: File) => {
    if (!editingDate) {
      setError("請先選擇主日日期並儲存資料");
      return;
    }
    const targetDate = editingDate;
    if (!currentService) {
      setError("請先儲存主日服事資料後再上傳 PPT");
      return;
    }
    setFinalPptUploading(true);
    setFeedback(null);
    setError(null);
    try {
      await uploadFinalSundayServicePpt(targetDate, file);
      setFeedback("已上傳最終 PPT");
      await loadServices({ preserveForm: true });
    } catch (err) {
      const message = err instanceof Error ? err.message : "上傳最終 PPT 失敗";
      setError(message);
    } finally {
      setFinalPptUploading(false);
      if (finalPptInputRef.current) {
        finalPptInputRef.current.value = "";
      }
    }
  };

  const handleFinalPptFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) {
      return;
    }
    void handleFinalPptUpload(file);
  };

  const handleEmailEditorInput = useCallback((event: FormEvent<HTMLDivElement>) => {
    setEmailBodyHtml(event.currentTarget.innerHTML);
  }, []);

  const executeEditorCommand = useCallback(
    (command: string, value?: string) => {
      if (typeof document === "undefined") {
        return;
      }
      const editor = emailEditorRef.current;
      if (!editor) {
        return;
      }
      editor.focus();
      try {
        document.execCommand(command, false, value);
        setEmailBodyHtml(editor.innerHTML);
      } catch {
        // ignore command errors
      }
    },
    [],
  );

  const handleEditorMenuAction = useCallback(
    (command: string) => {
      if (command === "createLink") {
        const url = window.prompt("輸入連結網址", "https://");
        if (url) {
          executeEditorCommand(command, url);
        }
        return;
      }
      if (command === "removeFormat") {
        executeEditorCommand("removeFormat");
        executeEditorCommand("unlink");
        return;
      }
      executeEditorCommand(command);
    },
    [executeEditorCommand],
  );

  const handleEmailBodySave = async () => {
    if (!editingDate) {
      setError("請先選擇主日日期");
      return;
    }
    const targetDate = editingDate;
    setEmailBodySaving(true);
    setFeedback(null);
    setEmailBodyError(null);
    try {
      const result = await updateSundayServiceEmailBody(targetDate, emailBodyHtml);
      setEmailBodyHtml(result.html ?? "");
      setFeedback("已更新 email 內容");
      await loadServices({ preserveForm: true });
    } catch (err) {
      const message = err instanceof Error ? err.message : "儲存 email 內容失敗";
      setEmailBodyError(message);
    } finally {
      setEmailBodySaving(false);
    }
  };

  const handleDownloadFinalPpt = async (entry: SundayServiceEntry) => {
    if (!entry.finalPptFilename) {
      setError("尚未上傳最終 PPT");
      return;
    }
    setFinalPptDownloading(entry.date);
    setFeedback(null);
    setError(null);
    try {
      const blob = await downloadFinalSundayServicePpt(entry.date);
      if (blob.size === 0) {
        throw new Error("下載的檔案內容為空");
      }
      const fileName =
        entry.finalPptFilename && entry.finalPptFilename.trim().length > 0
          ? entry.finalPptFilename
          : `聖道教會${formatDisplayDate(entry.date)}主日崇拜.pptx`;
      const url = window.URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = fileName;
      document.body.appendChild(anchor);
      anchor.click();
      document.body.removeChild(anchor);
      window.URL.revokeObjectURL(url);
      setFeedback(`已下載 ${fileName}`);
    } catch (err) {
      const message = err instanceof Error ? err.message : "下載最終 PPT 失敗";
      setError(message);
    } finally {
      setFinalPptDownloading(null);
    }
  };

  const handleSendEmail = async (entry: SundayServiceEntry) => {
    if (!entry.finalPptFilename) {
      setError("請先上傳最終 PPT");
      return;
    }
    setEmailSending(entry.date);
    setFeedback(null);
    setError(null);
    try {
      const result = await sendSundayServiceEmail(entry.date);
      const count = result.recipients.length;
      setFeedback(`已發送主日服事 email 給 ${count} 位同工`);
    } catch (err) {
      const message = err instanceof Error ? err.message : "發送 email 失敗";
      setError(message);
    } finally {
      setEmailSending(null);
    }
  };

  const handleRefresh = async () => {
    setFeedback(null);
    setError(null);
    setStatus("loading");
    try {
      const [serviceData, resourceData, bookData] = await Promise.all([
        fetchSundayServices(),
        fetchSundayResources(),
        fetchScriptureBooks(),
      ]);
      setServices(serviceData);
      setResources(resourceData);
      setScriptureBooks(bookData);
      if (editingDate) {
        const latest = serviceData.find((entry) => entry.date === editingDate);
        if (latest) {
          setForm(toForm(latest));
        }
      }
      setStatus("ready");
    } catch (err) {
      const message = err instanceof Error ? err.message : "重新載入失敗";
      setError(message);
      setStatus("error");
    }
  };

  const formatDisplayDate = (value: string) => {
    if (!value) {
      return "";
    }
    const trimmed = value.trim();
    const isoMatch = trimmed.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (isoMatch) {
      return trimmed;
    }
    const ymdSlashMatch = trimmed.match(/^(\d{4})\/(\d{2})\/(\d{2})$/);
    if (ymdSlashMatch) {
      const [, year, month, day] = ymdSlashMatch;
      return `${year}-${month}-${day}`;
    }
    const mdySlashMatch = trimmed.match(/^(\d{2})\/(\d{2})\/(\d{4})$/);
    if (mdySlashMatch) {
      const [, month, day, year] = mdySlashMatch;
      return `${year}-${month}-${day}`;
    }
    const timestamp = Date.parse(trimmed);
    if (Number.isNaN(timestamp)) {
      return trimmed;
    }
    const formatter = new Intl.DateTimeFormat("zh-TW", {
      timeZone: "Asia/Taipei",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
    });
    const formattedParts = formatter.formatToParts(new Date(timestamp));
    let year: string | undefined;
    let month: string | undefined;
    let day: string | undefined;
    for (const part of formattedParts) {
      if (part.type === "year") {
        year = part.value;
      } else if (part.type === "month") {
        month = part.value;
      } else if (part.type === "day") {
        day = part.value;
      }
    }
    if (year && month && day) {
      return `${year}-${month}-${day}`;
    }
    return trimmed;
  };

  const formatDonationAmount = (value?: number | null) => {
    if (typeof value !== "number" || Number.isNaN(value)) {
      return "-";
    }
    return new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: "USD",
      minimumFractionDigits: 0,
      maximumFractionDigits: 2,
    }).format(value); 
  };

  const isFormVisible = Boolean(editingDate) || showCreateForm;

  return (
    <div className="space-y-8">
      <header className="rounded-lg border border-blue-100 bg-blue-50 p-6">
        <div className="flex flex-col gap-4 md:flex-row md:items-center md:justify-between">
          <div>
            <h2 className="text-2xl font-bold text-gray-900">{view === "history" ? "歷史主日服事" : "主日服事管理"}</h2>
            <p className="mt-1 text-sm text-gray-600">
              管理主日服事同工、詩歌、讀經經文與家事報告。
            </p>
          </div>
          <div className="flex flex-wrap gap-3">
            <Link
              href={view === "history" ? "/admin/sunday-service" : "/admin/sunday-service/history"}
              className="rounded border border-blue-300 px-4 py-2 text-sm font-semibold text-blue-700 hover:bg-blue-100"
            >
              {view === "history" ? "本週及未來安排" : "歷史主日"}
            </Link>
            <button
              type="button"
              className="rounded border border-green-300 px-4 py-2 text-sm font-semibold text-green-700 hover:bg-green-100"
              onClick={handleStartCreate}
              disabled={status === "loading" || saving}
            >
              新增主日服事
            </button>
            <Link
              href="/admin/sunday-workers"
              className="rounded border border-amber-300 px-4 py-2 text-sm font-semibold text-amber-800 hover:bg-amber-50"
            >
              管理同工名單
            </Link>
            <Link
              href="/admin/sunday-service/songs"
              className="rounded border border-blue-300 px-4 py-2 text-sm font-semibold text-blue-700 hover:bg-blue-100"
            >
              詩歌管理
            </Link>
            <button
              type="button"
              className="rounded border border-gray-300 px-4 py-2 text-sm font-semibold text-gray-700 hover:bg-gray-100"
              onClick={handleRefresh}
              disabled={status === "loading"}
            >
              重新載入
            </button>
          </div>
        </div>
      </header>

      {view === "upcoming" && <SundayPresenterFolder />}
      {view === "upcoming" && <SundayPrayerSection onSaved={() => { void loadServices(); }} />}

      {error && (
        <div className="rounded border border-red-200 bg-red-50 p-4 text-sm text-red-700">
          {error}
        </div>
      )}
      {feedback && (
        <div className="rounded border border-green-200 bg-green-50 p-4 text-sm text-green-700">
          {feedback}
        </div>
      )}

      <section className="rounded-lg border border-gray-200 bg-white p-6 shadow-sm">
        <header className="mb-4 flex items-center justify-between">
          <h3 className="text-lg font-semibold text-gray-800">{view === "history" ? "歷史紀錄" : "本週及未來安排"}</h3>
          <span className="text-sm text-gray-500">共 {visibleServices.length} 筆</span>
        </header>
        <div className="overflow-auto">
          <table className="min-w-full table-fixed text-left text-sm">
            <thead>
              <tr className="bg-gray-50 text-xs uppercase text-gray-500">
                <th className="w-32 px-3 py-2">日期</th>
                <th className="w-24 px-3 py-2">司會</th>
                <th className="w-24 px-3 py-2">領詩</th>
                <th className="w-24 px-3 py-2">司琴</th>
                <th className="w-24 px-3 py-2">後台</th>
                <th className="w-40 px-3 py-2">詩歌 / 回應</th>
                <th className="w-40 px-3 py-2">講員 / 題目</th>
                <th className="w-56 px-3 py-2">讀經</th>
                <th className="w-40 px-3 py-2">讀經同工</th>
                <th className="w-24 px-3 py-2 text-right">奉獻</th>
                <th className="w-44 px-3 py-2">操作</th>
              </tr>
            </thead>
            <tbody>
              {visibleServices.map((entry: SundayServiceEntry) => {
                const scriptureLines = formatScriptureDisplay(entry.scripture, bookNameMap);
                const entryDateValue = entry.date?.trim() ?? "";
                const isUpcoming = upcomingServiceDate ? entryDateValue === upcomingServiceDate : false;
                const isEditing = editingDate === entry.date;
                const rowClasses = [
                  "border-t border-gray-100 transition-colors",
                  isEditing ? "bg-blue-50" : "bg-white",
                ].join(" ");
                return (
                  <tr key={entry.date} className={rowClasses}>
                    <td className="px-3 py-2 font-medium text-gray-900">
                      <div className="flex items-center gap-2">
                        {!isUpcoming && (
                        <span>{formatDisplayDate(entry.date)}</span>
                        )}                        
                        {isUpcoming && (
                          <span className="rounded-full bg-amber-200 px-2 py-0.5 text-xs font-semibold text-amber-900">
                            {formatDisplayDate(entry.date)}
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-3 py-2 text-gray-700">{displayLabel(entry.presider)}</td>
                    <td className="px-3 py-2 text-gray-700">{displayLabel(entry.worshipLeader)}</td>
                    <td className="px-3 py-2 text-gray-700">{displayLabel(entry.pianist)}</td>
                    <td className="px-3 py-2 text-gray-700">{displayLabel(entry.technicalSupport)}</td>
                    <td className="px-3 py-2 text-gray-700">
                      <div className="flex flex-col">
                        <span>{displayLabel(entry.hymn)}</span>
                        <span className="text-xs text-gray-500">回應：{displayLabel(entry.responseHymn)}</span>
                        {(entry.hymnNotes || entry.responseHymnNotes) && <span className="text-xs text-amber-700">{[entry.hymnNotes, entry.responseHymnNotes].filter(Boolean).join("；")}</span>}
                      </div>
                    </td>
                    <td className="px-3 py-2 text-gray-700">
                      <div className="flex flex-col">
                        <span>{displayLabel(entry.sermonSpeaker)}</span>
                        <span className="text-xs text-gray-500">{entry.sermonTitle ?? ""}</span>
                      </div>
                    </td>
                    <td className="px-3 py-2 text-gray-700">
                      {scriptureLines.length > 0 ? (
                        <div className="flex flex-col">
                          {scriptureLines.map((label, idx) => (
                            <span key={`${entry.date}-scripture-${idx}`}>{label}</span>
                          ))}
                        </div>
                      ) : (
                        <span>-</span>
                      )}
                    </td>
                    <td className="px-3 py-2 text-gray-700">
                      {(entry.scriptureReaders && entry.scriptureReaders.length > 0
                        ? entry.scriptureReaders.map(displayLabel).join("、")
                        : "-")}
                    </td>
                    <td className="px-3 py-2 text-right text-gray-700">
                      {formatDonationAmount(entry.donationAmount)}
                    </td>
                    <td className="px-3 py-2">
                      <div className="flex flex-wrap gap-2">
                        <button
                          type="button"
                          className="rounded border border-gray-300 px-3 py-1 text-xs font-semibold text-gray-700 hover:bg-gray-100"
                          onClick={() => handleEdit(entry)}
                          disabled={saving}
                        >
                          編輯
                        </button>

                        <button
                          type="button"
                          className="rounded border border-red-200 px-3 py-1 text-xs font-semibold text-red-600 hover:bg-red-50 disabled:cursor-not-allowed disabled:border-red-100 disabled:text-red-300"
                          onClick={() => handleDelete(entry.date)}
                          disabled={saving}
                        >
                          刪除
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
              {visibleServices.length === 0 && (
                <tr>
                  <td colSpan={11} className="px-3 py-6 text-center text-sm text-gray-500">
                    {view === "history" ? "尚無歷史主日紀錄。" : "尚未建立本週或未來的主日安排。"}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>

      {isFormVisible && (
        <section className="grid gap-6 lg:grid-cols-[2fr_1fr]">
          <div className="rounded-lg border border-gray-200 bg-white p-6 shadow-sm">
            <h3 className="mb-4 text-lg font-semibold text-gray-800">
              {editingDate ? `編輯 ${formatDisplayDate(editingDate)} 主日` : "新增主日服事"}
            </h3>
          {editingDate && (
            <div className="mb-4 space-y-3 rounded border border-blue-100 bg-blue-50 p-4">
              <div className="flex flex-wrap items-center gap-3">
                <button
                  type="button"
                  className="rounded border border-blue-300 px-4 py-2 text-sm font-semibold text-blue-700 hover:bg-blue-100 disabled:cursor-not-allowed disabled:border-blue-200 disabled:text-blue-300"
                  onClick={() => handleGeneratePpt(editingDate)}
                  disabled={pptGenerating === editingDate || saving}
                >
                  {pptGenerating === editingDate ? "生成中…" : "生成 PPT"}
                </button>
                <button
                  type="button"
                  className="rounded border border-green-300 px-4 py-2 text-sm font-semibold text-green-700 hover:bg-green-100 disabled:cursor-not-allowed disabled:border-green-200 disabled:text-green-300"
                  onClick={() => currentService && handleDownloadFinalPpt(currentService)}
                  disabled={
                    !currentService?.finalPptFilename ||
                    finalPptDownloading === editingDate ||
                    saving
                  }
                >
                  {finalPptDownloading === editingDate
                    ? "下載中…"
                    : currentService?.finalPptFilename
                      ? "下載最終 PPT"
                      : "尚未上傳"}
                </button>
                <button
                  type="button"
                  className="rounded border border-purple-300 px-4 py-2 text-sm font-semibold text-purple-700 hover:bg-purple-100 disabled:cursor-not-allowed disabled:border-purple-200 disabled:text-purple-300"
                  onClick={() => currentService && handleSendEmail(currentService)}
                  disabled={
                    !currentService?.finalPptFilename ||
                    emailSending === editingDate ||
                    saving
                  }
                >
                  {emailSending === editingDate ? "發送中…" : "發送 email"}
                </button>
              </div>
              {pptGenerating === editingDate && <p role="status" className="text-sm text-blue-800">正在生成 {editingDate} 的 PPT，完成後會開始下載…</p>}
              {pptResult?.date === editingDate && (
                <div role={pptResult.failed ? "alert" : "status"} className={`whitespace-pre-line rounded border p-3 text-sm ${pptResult.failed ? "border-red-200 bg-red-50 text-red-800" : pptResult.cloudPending ? "border-amber-200 bg-amber-50 text-amber-900" : "border-green-200 bg-green-50 text-green-800"}`}>
                  {pptResult.message}
                </div>
              )}
              <div className="flex flex-wrap items-center gap-3 text-sm">
                <span className="font-semibold text-gray-700">上傳最終 PPT</span>
                <input
                  ref={finalPptInputRef}
                  type="file"
                  accept=".pptx"
                  className="text-sm"
                  onChange={handleFinalPptFileChange}
                  disabled={finalPptUploading || saving || !currentService}
                />
                <span className="text-xs text-gray-500">僅接受 .pptx 檔案</span>
              </div>
              <p className="text-xs text-gray-600">
                {finalPptUploading
                  ? "最終 PPT 上傳中…"
                  : currentService?.finalPptFilename
                    ? `目前檔案：${currentService.finalPptFilename}`
                    : "尚未上傳最終 PPT"}
              </p>
              {currentService?.finalPptFilename && (
                <div className="space-y-3 rounded border border-purple-200 bg-white/90 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <span className="text-sm font-semibold text-purple-900">同工 Email 內容</span>
                    <button
                      type="button"
                      className="rounded border border-purple-300 px-3 py-1 text-xs font-semibold text-purple-700 hover:bg-purple-50 disabled:cursor-not-allowed disabled:border-purple-100 disabled:text-purple-300"
                      onClick={handleEmailBodySave}
                      disabled={emailBodySaving || saving || emailBodyLoading}
                    >
                      {emailBodySaving ? "儲存中…" : "儲存 Email 內容"}
                    </button>
                  </div>
                  <div className="flex flex-wrap gap-2 rounded border border-purple-100 bg-purple-50 p-2 text-xs font-semibold text-purple-800">
                    {[
                      { label: "B", title: "粗體", command: "bold" },
                      { label: "I", title: "斜體", command: "italic" },
                      { label: "U", title: "底線", command: "underline" },
                      { label: "•", title: "項目符號", command: "insertUnorderedList" },
                      { label: "1.", title: "編號清單", command: "insertOrderedList" },
                      { label: "Link", title: "加入連結", command: "createLink" },
                      { label: "清除格式", title: "移除格式", command: "removeFormat" },
                    ].map((item) => (
                      <button
                        key={item.command}
                        type="button"
                        className="rounded border border-purple-200 px-2 py-1 hover:bg-white disabled:cursor-not-allowed disabled:opacity-50"
                        onClick={() => handleEditorMenuAction(item.command)}
                        disabled={emailBodySaving || saving || emailBodyLoading}
                        title={item.title}
                      >
                        {item.label}
                      </button>
                    ))}
                  </div>
                  <div
                    ref={emailEditorRef}
                    className="min-h-[200px] w-full rounded border border-purple-200 bg-white px-3 py-2 text-sm text-gray-800 shadow-inner focus:outline-none focus:ring-2 focus:ring-purple-200"
                    contentEditable
                    suppressContentEditableWarning
                    onInput={handleEmailEditorInput}
                    aria-label="Email 內容編輯器"
                  />
                  {emailBodyLoading && (
                    <p className="text-xs text-purple-500">Email 內容載入中…</p>
                  )}
                  {emailBodyError && (
                    <p className="text-xs text-red-600">{emailBodyError}</p>
                  )}
                  <p className="text-xs text-gray-500">
                    上傳最終 PPT 後會自動產生 email 內容，您可以在此調整並儲存，送出 email 時會套用此 HTML。
                  </p>
                </div>
              )}
            </div>
          )}
          <form className="space-y-4" onSubmit={handleSubmit}>
            {unavailableAssignments.length > 0 && (
              <p role="status" className="rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-900">
                {unavailableAssignments.map(workerOptionLabel).join("、")}於 {form.date} 無法服事。
                已有安排保留顯示，請改選可出席同工後再儲存；如請假日期有誤，請至同工名單修正。
              </p>
            )}
            <div>
              <label className="mb-1 block text-sm font-semibold text-gray-700">主日日期</label>
              <input
                type="date"
                className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                value={form.date}
                onChange={handleInputChange("date")}
                disabled={saving}
                required
              />
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <input
                  id="holdHolyCommunion"
                  type="checkbox"
                  className="h-4 w-4 rounded border-gray-300 text-blue-600 focus:ring-blue-500"
                  checked={form.holdHolyCommunion}
                  onChange={handleCheckboxChange("holdHolyCommunion")}
                  disabled={saving}
                />
                <label
                  htmlFor="holdHolyCommunion"
                  className="text-sm font-semibold text-gray-700"
                >
                  守聖餐
                </label>
                <span className="text-xs text-gray-500">每月第一個主日會自動勾選</span>
              </div>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-sm font-semibold text-gray-700">司會</label>
                <select
                  className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                  value={form.presider}
                  onChange={handleInputChange("presider")}
                  disabled={saving}
                >
                  {savedAssignmentOption(form.presider, presiderOptions)}
                  <option value="">未指定</option>
                  {presiderOptions.map((name) => (
                    <option key={`presider-${name}`} value={name} disabled={unavailableWorkerNames.has(name) || name === form.technicalSupport}>
                      {workerOptionLabel(name)}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-sm font-semibold text-gray-700">領詩</label>
                <select
                  className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                  value={form.worshipLeader}
                  onChange={handleInputChange("worshipLeader")}
                  disabled={saving}
                >
                  {savedAssignmentOption(form.worshipLeader, worshipLeaderOptions)}
                  <option value="">未指定</option>
                  {worshipLeaderOptions.map((name) => (
                    <option key={`worship-leader-${name}`} value={name} disabled={unavailableWorkerNames.has(name)}>
                      {workerOptionLabel(name)}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-sm font-semibold text-gray-700">司琴</label>
                <select
                  className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                  value={form.pianist}
                  onChange={handleInputChange("pianist")}
                  disabled={saving}
                >
                  {savedAssignmentOption(form.pianist, pianistOptions)}
                  <option value="">未指定</option>
                  {pianistOptions.map((name) => (
                    <option key={`pianist-${name}`} value={name} disabled={unavailableWorkerNames.has(name)}>
                      {workerOptionLabel(name)}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-sm font-semibold text-gray-700">後台</label>
                <select
                  className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                  value={form.technicalSupport}
                  onChange={handleInputChange("technicalSupport")}
                  disabled={saving}
                >
                  {savedAssignmentOption(form.technicalSupport, technicalSupportOptions)}
                  <option value="">未指定</option>
                  {technicalSupportOptions.map((name) => (
                    <option key={name} value={name} disabled={unavailableWorkerNames.has(name) || name === form.presider}>
                      {workerOptionLabel(name)}
                    </option>
                  ))}
                </select>
              </div>
              <div>
                <label className="mb-1 block text-sm font-semibold text-gray-700">證道講員</label>
                <select
                  className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                  value={form.sermonSpeaker}
                  onChange={handleInputChange("sermonSpeaker")}
                  disabled={saving}
                >
                  {savedAssignmentOption(form.sermonSpeaker, sermonSpeakerOptions)}
                  <option value="">未指定</option>
                  {sermonSpeakerOptions.map((name) => (
                    <option key={`speaker-${name}`} value={name} disabled={unavailableWorkerNames.has(name)}>
                      {workerOptionLabel(name)}
                    </option>
                  ))}
                </select>
              </div>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <label className="text-sm">詩歌 YouTube 播放連結<input type="url" className="mt-1 w-full rounded border px-3 py-2" value={form.hymnYoutubeUrl} onChange={e => setForm(prev => ({ ...prev, hymnYoutubeUrl: e.target.value }))} placeholder="有影片連結就不產生歌詞投影片" disabled={saving} /></label>
              <label className="text-sm">回應詩歌 YouTube 播放連結<input type="url" className="mt-1 w-full rounded border px-3 py-2" value={form.responseHymnYoutubeUrl} onChange={e => setForm(prev => ({ ...prev, responseHymnYoutubeUrl: e.target.value }))} placeholder="有影片連結就不產生歌詞投影片" disabled={saving} /></label>
              <label className="text-sm">詩歌當週演唱說明<input className="mt-1 w-full rounded border px-3 py-2" value={form.hymnNotes} onChange={e => setForm(prev => ({ ...prev, hymnNotes: e.target.value }))} placeholder="例如：只唱一、二、四節" /></label>
              <label className="text-sm">回應詩歌當週演唱說明<input className="mt-1 w-full rounded border px-3 py-2" value={form.responseHymnNotes} onChange={e => setForm(prev => ({ ...prev, responseHymnNotes: e.target.value }))} placeholder="例如：最後一節重複一次" /></label>
            </div>
            <div className="grid gap-4 md:grid-cols-2">
              <div>
                <label className="mb-1 block text-sm font-semibold text-gray-700">詩歌</label>
                <SundaySongPicker
                  displayLabels={resources.displayLabels}
                  value={form.hymn}
                  songs={songPickerSongs}
                  recentSongs={recentlyEnteredSongs}
                  onChange={(value) => setForm((prev) => ({ ...prev, hymn: value, hymnYoutubeUrl: value === prev.hymn ? prev.hymnYoutubeUrl : "" }))}
                  disabled={saving}
                  placeholder="未指定"
                />
              </div>
              <div>
                <label className="mb-1 block text-sm font-semibold text-gray-700">回應詩歌</label>
                <SundaySongPicker
                  displayLabels={resources.displayLabels}
                  value={form.responseHymn}
                  songs={songPickerSongs}
                  recentSongs={recentlyEnteredSongs}
                  onChange={(value) => setForm((prev) => ({ ...prev, responseHymn: value, responseHymnYoutubeUrl: value === prev.responseHymn ? prev.responseHymnYoutubeUrl : "" }))}
                  disabled={saving}
                  placeholder="未指定"
                />
              </div>
            </div>
            <div>
              <label className="mb-1 block text-sm font-semibold text-gray-700">讀經經文</label>
              <div className="space-y-3">
                {form.scriptures.map((selection, index) => {
                  const options = resolveBookOptions(selection.book);
                  return (
                    <div
                      key={`scripture-${index}`}
                      className="grid items-end gap-3 md:grid-cols-[minmax(0,2fr)_repeat(3,minmax(0,1fr))_auto]"
                    >
                      <select
                        className="rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                        value={selection.book}
                        onChange={handleScriptureFieldChange(index, "book")}
                        disabled={saving || options.length === 0}
                      >
                        <option value="">未指定</option>
                        {options.map((book) => (
                          <option key={`${index}-${book.slug}`} value={book.slug}>
                            {book.name}
                          </option>
                        ))}
                      </select>
                      <input
                        type="number"
                        min={1}
                        className="rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                        placeholder="章"
                        value={selection.chapter}
                        onChange={handleScriptureFieldChange(index, "chapter")}
                        disabled={saving}
                      />
                      <input
                        type="number"
                        min={1}
                        className="rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                        placeholder="起始經文"
                        value={selection.start}
                        onChange={handleScriptureFieldChange(index, "start")}
                        disabled={saving}
                      />
                      <input
                        type="number"
                        min={1}
                        className="rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                        placeholder="結束經文 (可留空)"
                        value={selection.end}
                        onChange={handleScriptureFieldChange(index, "end")}
                        disabled={saving}
                      />
                      {(form.scriptures.length > 1 || Object.values(selection).some(Boolean)) && (
                        <button
                          type="button"
                          className="rounded border border-red-200 px-3 py-2 text-sm font-semibold text-red-600 hover:bg-red-50 disabled:cursor-not-allowed disabled:border-red-100 disabled:text-red-300"
                          onClick={() => removeScriptureSelection(index)}
                          disabled={saving}
                        >
                          {form.scriptures.length > 1 ? "移除" : "清除經文"}
                        </button>
                      )}
                    </div>
                  );
                })}
                <button
                  type="button"
                  className="rounded border border-blue-300 px-3 py-2 text-sm font-semibold text-blue-700 hover:bg-blue-100 disabled:cursor-not-allowed disabled:border-blue-200 disabled:text-blue-300"
                  onClick={addScriptureSelection}
                  disabled={saving}
                >
                  新增經文段落
                </button>
              </div>
            </div>
            <div>
              <label className="mb-1 block text-sm font-semibold text-gray-700">讀經同工</label>
              <div className="space-y-3">
                {form.scriptureReaders.map((reader, index) => (
                  <div key={`reader-${index}`} className="flex flex-col gap-2 md:flex-row md:items-center">
                    <select
                      className="flex-1 rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                      value={reader}
                      onChange={handleScriptureReaderChange(index)}
                      disabled={saving || readerOptions.length === 0}
                    >
                      {savedAssignmentOption(reader, readerOptions)}
                      <option value="">{`選擇同工 ${index + 1}`}</option>
                      {readerOptions.map((name) => (
                        <option key={`reader-${index}-${name}`} value={name} disabled={unavailableWorkerNames.has(name)}>
                          {workerOptionLabel(name)}
                        </option>
                      ))}
                    </select>
                    {form.scriptureReaders.length > MIN_SCRIPTURE_READERS && (
                      <button
                        type="button"
                        className="whitespace-nowrap rounded border border-red-200 px-3 py-2 text-sm font-semibold text-red-600 hover:bg-red-50 disabled:cursor-not-allowed disabled:border-red-100 disabled:text-red-300"
                        onClick={() => removeScriptureReader(index)}
                        disabled={saving}
                      >
                        移除
                      </button>
                    )}
                  </div>
                ))}
                <button
                  type="button"
                  className="rounded border border-blue-300 px-3 py-2 text-sm font-semibold text-blue-700 hover:bg-blue-100 disabled:cursor-not-allowed disabled:border-blue-200 disabled:text-blue-300"
                  onClick={addScriptureReader}
                  disabled={saving}
                >
                  新增讀經同工
                </button>
              </div>
            </div>
            <div>
              <label className="mb-1 block text-sm font-semibold text-gray-700">證道題目</label>
              <input
                className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                placeholder="證道主題"
                value={form.sermonTitle}
                onChange={handleInputChange("sermonTitle")}
                disabled={saving}
              />
            </div>
            <div>
              <label className="mb-1 block text-sm font-semibold text-gray-700">奉獻金額 (USD)</label>
              <input
                type="number"
                min={0}
                step="0.01"
                className="w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                placeholder="如：1250.50"
                value={form.donationAmount}
                onChange={handleInputChange("donationAmount")}
                disabled={saving}
              />
              <p className="mt-1 text-xs text-gray-500">系統會以美元格式顯示於 PPT。</p>
            </div>
            <div>
              <label className="mb-1 block text-sm font-semibold text-gray-700">家事與報告</label>
              <textarea
                className="h-40 w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                value={form.announcementsMarkdown}
                onChange={handleInputChange("announcementsMarkdown")}
                disabled={saving}
                placeholder="例：\n- 本週小組聚會時間為……"
              />
            </div>
            {view === "history" ? (
            <div>
              <label className="mb-1 block text-sm font-semibold text-gray-700">歷史代禱事項</label>
              <textarea
                className="h-32 w-full rounded border border-gray-300 px-3 py-2 text-sm focus:border-blue-400 focus:outline-none"
                value={form.healthPrayerMarkdown}
                onChange={handleInputChange("healthPrayerMarkdown")}
                disabled={saving}
                placeholder="例：\n- 請為弟兄姊妹的身體健康代禱……"
              />
            </div>
            ) : <p className="text-sm text-gray-600">代禱事項由頁面上方的<a className="ml-1 text-blue-700 underline" href="#sunday-prayer">代禱事項管理區</a>統一維護。</p>}
            <div className="flex justify-end gap-3">
              {editingDate && (
                <button
                  type="button"
                  className="rounded border border-gray-300 px-4 py-2 text-sm font-semibold text-gray-700 hover:bg-gray-100"
                  onClick={handleCancelEdit}
                  disabled={saving}
                >
                  取消編輯
                </button>
              )}
              <button
                type="submit"
                className="rounded bg-blue-600 px-4 py-2 text-sm font-semibold text-white shadow hover:bg-blue-500 disabled:cursor-not-allowed disabled:bg-blue-300"
                disabled={saving}
              >
                {editingDate ? "更新" : "新增"}
              </button>
            </div>
            </form>
          </div>
        </section>
      )}


    </div>
  );
}
