import { ArrowRight, X } from "lucide-react";
import {
  createContext,
  useContext,
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";

export function Dialog({
  close,
  title,
  children,
  wide = false,
  explicitClose = false,
}: {
  close: () => void;
  title: string;
  children: ReactNode;
  wide?: boolean;
  explicitClose?: boolean;
}) {
  const { t } = useTranslation();
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = ref.current!;
    element.showModal();
    return () => element.close();
  }, []);
  return (
    <dialog
      className={wide ? "wide" : ""}
      ref={ref}
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault();
        if (!explicitClose) close();
      }}
      onClick={(e) => {
        if (!explicitClose && e.target === e.currentTarget) close();
      }}
    >
      <section>
        <header className="dialog-head">
          <h2>{title}</h2>
          <button className="icon" aria-label={t("close")} onClick={close}>
            <X />
          </button>
        </header>
        {children}
      </section>
    </dialog>
  );
}

type Confirm = (message: string, action?: string) => Promise<boolean>;
const Confirmation = createContext<Confirm | null>(null);

export function useConfirm() {
  const confirm = useContext(Confirmation);
  if (!confirm) throw new Error("Missing ConfirmationProvider");
  return confirm;
}

export function ConfirmationProvider({ children }: { children: ReactNode }) {
  const { t } = useTranslation();
  const [prompt, setPrompt] = useState<{ message: string; action?: string }>();
  const pending = useRef<((answer: boolean) => void) | null>(null);
  const ask = useCallback<Confirm>(
    (message, action) =>
      new Promise((resolve) => {
        pending.current?.(false);
        pending.current = resolve;
        setPrompt({ message, action });
      }),
    [],
  );
  useEffect(() => () => pending.current?.(false), []);
  function settle(answer: boolean) {
    pending.current?.(answer);
    pending.current = null;
    setPrompt(undefined);
  }
  return (
    <Confirmation.Provider value={ask}>
      {children}
      {prompt && (
        <Dialog title={t("confirmAction")} close={() => settle(false)}>
          <p className="confirm-message">{prompt.message}</p>
          <div className="row justify-end">
            <button className="secondary" onClick={() => settle(false)}>
              {t("cancel")}
            </button>
            <button className="action" onClick={() => settle(true)}>
              {prompt.action ?? t("proceed")}
            </button>
          </div>
        </Dialog>
      )}
    </Confirmation.Provider>
  );
}

export function Callout({ admin, open }: { admin: boolean; open: () => void }) {
  const { t } = useTranslation();
  return (
    <div className="callout">
      <div>
        <strong>{t("firstRun")}</strong>
        <p>{t(admin ? "firstRunHelp" : "memberHelp")}</p>
      </div>
      {admin && (
        <button className="action" onClick={open}>
          {t("addProfile")} <ArrowRight />
        </button>
      )}
    </div>
  );
}

export function UploadIllustration() {
  return (
    <svg className="upload-illustration" viewBox="0 0 170 118" fill="none" aria-hidden="true">
      <ellipse cx="85" cy="105" rx="62" ry="6" fill="#dce9e6" />
      <path d="M20 85c-12-21 0-48 22-55 15-4 29-27 56-23s35 26 49 41c12 14 10 30 1 40" fill="#e2f0ec" />
      <g transform="rotate(-12 63 55)">
        <rect
          x="33"
          y="17"
          width="66"
          height="82"
          rx="6"
          fill="#fff"
          stroke="#7fb5aa"
          strokeWidth="1.6"
        />
        <path d="M48 53l9-22h4l9 22h-5l-2-5H54l-2 5zm7-9h7l-3.5-9z" fill="#277a6b" />
        <path d="M48 64h34M48 72h26M48 80h31" stroke="#b8d5d0" strokeWidth="3" strokeLinecap="round" />
      </g>
      <g transform="rotate(10 111 65)">
        <path d="M86 23h36l18 17v56a6 6 0 0 1-6 6H86a6 6 0 0 1-6-6V29a6 6 0 0 1 6-6Z" fill="#227d6e" />
        <path d="M122 23v12a5 5 0 0 0 5 5h13" fill="#79bcab" />
        <path
          d="m108 39 3 4m-14 4h26m-6 1q-3 15-19 20m5-16q4 11 18 16"
          stroke="#fff"
          strokeWidth="3"
          strokeLinecap="round"
        />
        <path d="M95 80h31m-31 8h23" stroke="#93cdbe" strokeWidth="3" strokeLinecap="round" />
      </g>
      <path
        d="M18 34v12m-6-6h12m114-20v10m-5-5h10"
        stroke="#e0a84a"
        strokeWidth="2.7"
        strokeLinecap="round"
      />
      <circle cx="154" cy="81" r="3" fill="#88b4ab" />
      <circle cx="12" cy="68" r="2" fill="#88b4ab" />
    </svg>
  );
}
