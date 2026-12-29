// The key that signs an approval is made here, from the phone's passkey and a
// fingerprint, each time anew. It is not stored and never sent. PrivateVault knows
// its public half.

const WORDS = {
  hinglish: {
    name: "Hinglish", lang: "hi-Latn",
    open: "Fingerprint se kholein", opening: "Yahan aap agent ke kaam ko haan ya nahi kehte hain. Aapki haan ke bina kuch nahi hota.",
    enrol: "Is phone ko jodein", enrolling: "Yeh phone {org} ke liye haan ya nahi keh payega. Phone aapka fingerprint maangega.",
    again: "Ek baar aur fingerprint", number: "Yeh number office ko batayein", numberWhy: "Office isse mila kar pakka karega ki yeh aapka hi phone hai. Uske baad yahan kholein.",
    none: "Abhi koi sawaal nahi hai", noneWhy: "Naya sawaal aate hi yahan dikhega.",
    signs: "Aap iski manzoori denge", said: "Agent ne yeh dekha", agent: "Kisne poocha", left: "{n} minute bache hain", hours: "{n} ghante bache hain",
    retry: "Pichhli manzoori nahi chali, isliye dobara poocha gaya:", finger: "Phone par fingerprint lagayein", past: "Aaj ke jawab",
    APPROVED: "Haan ho gayi, kaam shuru ho raha hai", RUNNING: "Kaam chal raha hai", DONE: "Ho gaya", REFUSED: "Nahi kiya gaya", EXPIRED: "Samay nikal gaya, kuch nahi hua",
    UNKNOWN: "Pata nahi hua ya nahi. Khud jaakar check karein.",
    cancelled: "Fingerprint nahi hua. Dobara koshish karein.", unsupported: "Yeh phone ya browser isme nahi chalega. Naya Chrome ya Safari istemal karein.",
    different: "Jo dikhaya gaya aur jo sign hona tha woh alag hai. Kuch sign nahi hua. Office ko batayein.", offline: "Internet nahi mil raha. Dobara koshish karein.",
    old_link: "Yeh link purana hai ya ek baar chal chuka hai. Office se naya link maangein.", late: "Der ho gayi. Dobara koshish karein.",
    not_allowed: "Is phone ko abhi haan kehne ki ijaazat nahi hai. Office se poochein.", answered: "Is sawaal ka jawab ho chuka hai, ya samay nikal gaya.",
    all: "Poori jaankari", signed: "Haan kar chuke: {names}", waits: "Aapki haan mil gayi. {n} aur ki haan baaki hai.", needed: "{n} logon ki haan chahiye.",
    not_yours: "Yeh manzoori kisi aur ko deni hai.",
    stop: "Sab roko", stop_ask: "Saari payments rokein?",
    stop_what: "Koi file bank ke liye tayyar nahi hogi aur koi naya account nahi judega. Jis haan par kaam abhi nahi hua, woh khatam ho jaayegi.",
    stop_again: "Dobara chalu karne ke liye {n} logon ki haan chahiye.", stop_yes: "Haan, sab roko", back: "Wapas",
    stopped: "Sab ruka hua hai", stopped_by: "{name} ne roka, {time}",
    unsure: "Abhi pakka nahi. Payment wala computer jawab nahi de raha. Office ko turant phone karke sab rukwayein. Hum koshish karte rahenge.",
    bank: "Jo payment bank ja chuki hai woh isse nahi rukti. Uske liye turant bank ko phone karein, aur 1930 par bhi.",
    STOPPED: "Sab rukne par band hua",
  },
  hi: {
    name: "हिन्दी", lang: "hi",
    open: "फ़िंगरप्रिंट से खोलें", opening: "यहाँ आप एजेंट के काम को हाँ या नहीं कहते हैं। आपकी हाँ के बिना कुछ नहीं होता।",
    enrol: "इस फ़ोन को जोड़ें", enrolling: "यह फ़ोन {org} के लिए हाँ या नहीं कह पाएगा। फ़ोन आपका फ़िंगरप्रिंट माँगेगा।",
    again: "एक बार और फ़िंगरप्रिंट", number: "यह नंबर ऑफ़िस को बताएँ", numberWhy: "ऑफ़िस इसे मिलाकर पक्का करेगा कि यह आपका ही फ़ोन है। उसके बाद यहाँ खोलें।",
    none: "अभी कोई सवाल नहीं है", noneWhy: "नया सवाल आते ही यहाँ दिखेगा।",
    signs: "आप इसकी मंज़ूरी देंगे", said: "एजेंट ने यह देखा", agent: "किसने पूछा", left: "{n} मिनट बचे हैं", hours: "{n} घंटे बचे हैं",
    retry: "पिछली मंज़ूरी नहीं चली, इसलिए दोबारा पूछा गया:", finger: "फ़ोन पर फ़िंगरप्रिंट लगाएँ", past: "आज के जवाब",
    APPROVED: "हाँ हो गई, काम शुरू हो रहा है", RUNNING: "काम चल रहा है", DONE: "हो गया", REFUSED: "नहीं किया गया", EXPIRED: "समय निकल गया, कुछ नहीं हुआ",
    UNKNOWN: "पता नहीं हुआ या नहीं। ख़ुद जाकर जाँचें।",
    cancelled: "फ़िंगरप्रिंट नहीं हुआ। दोबारा कोशिश करें।", unsupported: "यह फ़ोन या ब्राउज़र इसमें नहीं चलेगा। नया Chrome या Safari इस्तेमाल करें।",
    different: "जो दिखाया गया और जो साइन होना था वह अलग है। कुछ साइन नहीं हुआ। ऑफ़िस को बताएँ।", offline: "इंटरनेट नहीं मिल रहा। दोबारा कोशिश करें।",
    old_link: "यह लिंक पुराना है या एक बार चल चुका है। ऑफ़िस से नया लिंक माँगें।", late: "देर हो गई। दोबारा कोशिश करें।",
    not_allowed: "इस फ़ोन को अभी हाँ कहने की इजाज़त नहीं है। ऑफ़िस से पूछें।", answered: "इस सवाल का जवाब हो चुका है, या समय निकल गया।",
    all: "पूरी जानकारी", signed: "हाँ कर चुके: {names}", waits: "आपकी हाँ मिल गई। {n} और की हाँ बाक़ी है।", needed: "{n} लोगों की हाँ चाहिए।",
    not_yours: "यह मंज़ूरी किसी और को देनी है।",
    stop: "सब रोको", stop_ask: "सारी पेमेंट रोकें?",
    stop_what: "कोई फ़ाइल बैंक के लिए तैयार नहीं होगी और कोई नया खाता नहीं जुड़ेगा। जिस हाँ पर काम अभी नहीं हुआ, वह ख़त्म हो जाएगी।",
    stop_again: "दोबारा चालू करने के लिए {n} लोगों की हाँ चाहिए।", stop_yes: "हाँ, सब रोको", back: "वापस",
    stopped: "सब रुका हुआ है", stopped_by: "{name} ने रोका, {time}",
    unsure: "अभी पक्का नहीं। पेमेंट वाला कंप्यूटर जवाब नहीं दे रहा। ऑफ़िस को तुरंत फ़ोन करके सब रुकवाएँ। हम कोशिश करते रहेंगे।",
    bank: "जो पेमेंट बैंक जा चुकी है वह इससे नहीं रुकती। उसके लिए तुरंत बैंक को फ़ोन करें, और 1930 पर भी।",
    STOPPED: "सब रुकने पर बंद हुआ",
  },
  en: {
    name: "English", lang: "en",
    open: "Open with fingerprint", opening: "Here you say yes or no to what an agent wants to do. Nothing happens without your yes.",
    enrol: "Add this phone", enrolling: "This phone will be able to say yes or no for {org}. It will ask for your fingerprint.",
    again: "Fingerprint once more", number: "Tell the office this number", numberWhy: "The office compares it, to be sure that this is your phone. After that, open it here.",
    none: "No question right now", noneWhy: "A new one appears here as soon as it comes.",
    signs: "This is what you approve", said: "What the agent saw", agent: "Who asks", left: "{n} minutes left", hours: "{n} hours left",
    retry: "The last approval was not accepted, so it is asked again:", finger: "Touch the fingerprint sensor", past: "Today's answers",
    APPROVED: "Approved, starting now", RUNNING: "Running", DONE: "Done", REFUSED: "Not done", EXPIRED: "Too late, nothing happened",
    UNKNOWN: "It is not known whether it happened. Please check yourself.",
    cancelled: "No fingerprint. Please try again.", unsupported: "This phone or browser cannot do it. Use an up-to-date Chrome or Safari.",
    different: "What was shown and what was to be signed differ. Nothing was signed. Tell the office.", offline: "No internet. Please try again.",
    old_link: "This link is too old, or was used already. Ask the office for a new one.", late: "This took too long. Please try again.",
    not_allowed: "This phone may not say yes yet. Ask the office.", answered: "This question has its answer already, or its time is over.",
    warned: "Warning", warned_since: "Known since {time}", warned_yes: "Your yes says that you have read this.", warned_late: "This came after the first yes, so you are asked again.", new_warning: "A new warning has just come. Please read it, then answer again.",
    until_now: "Until now", new_text: "New text", not_yet: "Nothing is kept under this name yet.", gone: "After your yes this text is gone.",
    rest: "The rest is the same as in the new text.", read_first: "Read to the end, then you can say yes.", lines: "{n} empty lines", spaces: "{n} spaces",
    all: "All details", signed: "Said yes: {names}", waits: "Your yes is in. {n} more to come.", needed: "{n} people have to say yes.",
    not_yours: "Somebody else has to approve this.",
    stop: "Stop everything", stop_ask: "Stop all payments?",
    stop_what: "No file will be made ready for the bank, and no new account is added. A yes that was not carried out yet ends.",
    stop_again: "To start again, {n} people have to say yes.", stop_yes: "Yes, stop everything", back: "Back",
    stopped: "Everything is stopped", stopped_by: "Stopped by {name}, {time}",
    unsure: "Not certain yet. The computer for the payments does not answer. Phone the office at once and have everything stopped. We keep trying.",
    bank: "A payment that has reached the bank is not stopped by this. Phone your bank at once, and 1930 too.",
    STOPPED: "Ended when everything was stopped",
  },
};

const view = document.getElementById("view");
const text = new TextEncoder();
let language = WORDS[remembered("language")] ? remembered("language") : "hinglish";
let organisation = "";
let stop = {}; // is there a switch, is it off, and how many put it on again
let turn = 0; // what was on its way does not replace a screen that came later
let screen = () => {};
let timer = 0;

// ---------------------------------------------------------------- the phone's key

const SALT = "cbrain approver key 1";
const PKCS8 = [0x30, 0x2e, 2, 1, 0, 0x30, 5, 6, 3, 0x2b, 0x65, 0x70, 4, 0x22, 4, 0x20];

class Told extends Error {}
const sha256 = async (bytes) => new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
const base64 = (bytes) => btoa(String.fromCharCode(...new Uint8Array(bytes)));
const prf = async () => ({ prf: { eval: { first: await sha256(text.encode(SALT)) } } });

async function asked(ceremony) {
  try {
    return await ceremony;
  } catch (error) {
    throw new Told(error.name === "NotAllowedError" || error.name === "AbortError" ? "cancelled" : "unsupported");
  }
}

async function newPasskey() {
  if (!window.PublicKeyCredential) throw new Told("unsupported");
  const made = await asked(navigator.credentials.create({ publicKey: {
    rp: { name: organisation },
    user: { id: crypto.getRandomValues(new Uint8Array(16)), name: organisation, displayName: organisation },
    challenge: crypto.getRandomValues(new Uint8Array(32)),
    pubKeyCredParams: [{ type: "public-key", alg: -7 }, { type: "public-key", alg: -257 }],
    authenticatorSelection: { residentKey: "required", userVerification: "required" },
    extensions: await prf(),
  } }));
  const result = made.getClientExtensionResults().prf;
  if (!result?.enabled && !result?.results) throw new Told("unsupported");
  remember("passkey", base64(made.rawId));
}

// One fingerprint, one use.
async function withKey(use) {
  if (!window.PublicKeyCredential) throw new Told("unsupported");
  // Without its name the phone asks which passkey, if it has several.
  const passkey = remembered("passkey");
  const wanted = { publicKey: {
    challenge: crypto.getRandomValues(new Uint8Array(32)),
    userVerification: "required",
    allowCredentials: passkey ? [{ type: "public-key", id: Uint8Array.from(atob(passkey), (c) => c.charCodeAt(0)) }] : [],
    extensions: await prf(),
  } };
  const found = await asked(navigator.credentials.get(wanted)).catch((error) => {
    remember("passkey", null); // it may be gone from the phone
    throw error;
  });
  const secret = found.getClientExtensionResults().prf?.results?.first;
  if (!secret) throw new Told("unsupported");
  const material = await crypto.subtle.importKey("raw", secret, "HKDF", false, ["deriveBits"]);
  const seed = new Uint8Array(await crypto.subtle.deriveBits(
    { name: "HKDF", hash: "SHA-256", salt: new Uint8Array(), info: text.encode("ed25519 approval signer") }, material, 256));
  const packed = new Uint8Array([...PKCS8, ...seed]);
  try {
    const key = await crypto.subtle.importKey("pkcs8", packed, "Ed25519", true, ["sign"]);
    const { x } = await crypto.subtle.exportKey("jwk", key);
    return await use({
      publicKey: x.replaceAll("-", "+").replaceAll("_", "/") + "=",
      sign: async (document) => "ed25519:" + base64(await crypto.subtle.sign("Ed25519", key, text.encode(canonical(document)))),
    });
  } catch (error) {
    if (error.name === "NotSupportedError") throw new Told("unsupported");
    throw error;
  } finally {
    seed.fill(0);
    packed.fill(0);
    new Uint8Array(secret).fill(0);
  }
}

// RFC 8785, for what PrivateVault signs: no fractions.
function canonical(value) {
  if (value === null || typeof value === "boolean" || typeof value === "string") return JSON.stringify(value);
  if (Number.isSafeInteger(value)) return String(value);
  if (Array.isArray(value)) return `[${value.map(canonical).join()}]`;
  if (typeof value === "object") {
    return `{${Object.keys(value).sort().map((key) => `${JSON.stringify(key)}:${canonical(value[key])}`).join()}}`;
  }
  throw new Told("different");
}

const digest = async (value) =>
  "sha256:" + [...await sha256(text.encode(canonical(value)))].map((byte) => byte.toString(16).padStart(2, "0")).join("");

// ------------------------------------------------------------------ the server

async function api(path, body = {}) {
  let response;
  try {
    response = await fetch(`/api/${path}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    throw new Told("offline");
  }
  const answer = await response.json().catch(() => ({ error: `error ${response.status}` }));
  if (!response.ok) throw Object.assign(new Error(answer.error), { status: response.status, code: answer.code });
  return answer;
}

// For the record: which phone signed. It is what the browser says of itself.
function device() {
  const said = navigator.userAgent;
  const make = /iPhone|iPad|Android[^;)]*(?:; ?[^;)]+)?|Macintosh|Windows|Linux/.exec(said)?.[0] ?? "";
  const browser = /Edg|SamsungBrowser|Firefox|Chrome|Safari/.exec(said)?.[0] ?? "";
  return [make, browser].filter(Boolean).join(", ");
}

async function enrol(code) {
  return withKey(async (key) => {
    const document = { spec: "cbrain-desk-enrol/0.1", origin: location.origin, code };
    return api("enrol", { code, device: device(), public_key: key.publicKey, signature: await key.sign(document) });
  });
}

async function login() {
  const { nonce } = await api("nonce");
  await withKey(async (key) => {
    const document = { spec: "cbrain-desk-login/0.1", origin: location.origin, nonce };
    await api("login", { nonce, public_key: key.publicKey, signature: await key.sign(document) });
  });
}

async function stopEverything() {
  const { nonce } = await api("nonce");
  ({ stop } = await withKey(async (key) => {
    const document = { spec: "cbrain-desk-stop/0.1", origin: location.origin, nonce };
    return api("stop", { nonce, public_key: key.publicKey, signature: await key.sign(document) });
  }));
}

async function answer(question, decision) {
  const { draft, request, artifact } = await api("draft", { request_id: question.request_id, decision, language });
  // The server wrote this paper. It has to say what this phone showed.
  const action = await digest(question.action);
  const shown = await digest(question.presentation);
  // For a warning on the screen, and only for that one, PrivateVault takes the yes.
  const { warnings } = question.presentation;
  const named = warnings.length
    ? await digest({ spec: "pv-guard-findings/0.1", findings: warnings }) : "sha256:" + "0".repeat(64);
  const same = canonical(request.action) === canonical(question.action)
    && request.request_id === question.request_id && artifact.request_id === question.request_id
    && request.action_digest === action && artifact.action_digest === action
    && request.presentation_digest === shown && artifact.presentation_digest === shown
    && request.decision_input_digest === named && artifact.decision_input_digest === named
    && artifact.approval_request_digest === await digest(request)
    && artifact.decision === decision;
  if (!same) throw new Told("different");
  return withKey(async (key) => api("answer", { draft, signature: await key.sign(artifact) }));
}

// ------------------------------------------------------------------- the screens

// What was never put into the other two languages is said in English.
const phrase = (name) => WORDS[language][name] ?? WORDS.en[name];
const spoken = (error) => phrase(error instanceof Told ? error.message : error.code) ?? error.message;
const word = (name, values = {}) =>
  phrase(name).replace(/\{(\w+)\}/g, (_, key) => values[key]);

function element(tag, content, attributes = {}) {
  const made = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === "onclick") made.addEventListener("click", value);
    else made.setAttribute(name, value);
  }
  made.append(...[content ?? []].flat());
  return made;
}

// Characters that nobody sees can turn a text around. Hindi's two joiners stay.
const visible = (value) => (typeof value === "string" ? value : canonical(value))
  .replace(/(?![\u200c\u200d])\p{C}/gu, (char) => `[U+${char.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}]`);

const rupees = (paise) => new Intl.NumberFormat("en-IN", {
  style: "currency", currency: "INR", minimumFractionDigits: paise % 100 ? 2 : 0,
}).format(paise / 100);
const formed = (form, value) => (form === "rupees" && Number.isSafeInteger(value) ? rupees(value) : visible(value));

const rows = (list) => element("dl", list.map(([label, value]) =>
  element("div", [element("dt", label), element("dd", value)])));

function show(...parts) {
  view.replaceChildren(...parts);
}

// Always in sight, on the screens that have a way back.
function stopper(back) {
  const here = back && stop.stopped === false;
  document.getElementById("stop").replaceChildren(
    ...(here ? [element("button", word("stop"), { type: "button", onclick: () => stopping(back) })] : []));
}

// Buttons rest while one of them works, and say what went wrong.
function button(name, className, work) {
  return element("button", name, { type: "button", class: className, onclick: async (event) => {
    const place = event.target.closest("section");
    place.querySelector(".bad")?.remove();
    const all = [...document.querySelectorAll("button")];
    all.forEach((one) => { one.disabled = true; });
    try {
      await work();
    } catch (error) {
      if (error.status === 401) return locked();
      const said = spoken(error);
      place.querySelector(".choose").before(element("p", said, { class: "bad", role: "alert" }));
    } finally {
      all.forEach(wake);
    }
  } });
}

// A yes to a text rests until its end was on the screen.
const unread = new WeakSet();
const wake = (one) => { one.disabled = unread.has(one); };

function enrolling(code) {
  screen = () => enrolling(code);
  stopper(null);
  const finish = async () => numbered((await enrol(code)).number);
  show(element("section", [
    element("h1", word("enrol")), element("p", word("enrolling", { org: organisation })),
    element("div", button(word("enrol"), "yes", async () => {
      await newPasskey();
      // Some phones want a new touch for the second fingerprint.
      screen = () => show(element("section", [
        element("h1", word("again")), element("div", button(word("again"), "yes", finish), { class: "choose" }),
      ]));
      screen();
    }), { class: "choose" }),
  ]));
}

function numbered(number) {
  screen = () => numbered(number);
  history.replaceState(null, "", "/");
  show(element("section", [
    element("h1", word("number")), element("p", number, { class: "number" }), element("p", word("numberWhy")),
    element("div", button(word("open"), "yes", enter), { class: "choose" }),
  ]));
}

function locked() {
  clearTimeout(timer);
  turn += 1;
  screen = locked;
  show(...stopped(), element("section", [
    element("h1", organisation), element("p", word("opening")),
    element("div", button(word("open"), "yes", enter), { class: "choose" }),
  ]));
  stopper(locked);
}

// How it stands. By whom is told only to those who are in.
function stopped() {
  if (!stop.stopped) return [];
  const time = new Intl.DateTimeFormat(language === "hi" ? "hi-IN" : "en-IN", { dateStyle: "medium", timeStyle: "short" });
  return [element("section", [
    element("h1", word("stopped")),
    ...(stop.by ? [element("p", word("stopped_by", { name: visible(stop.by), time: time.format(stop.at * 1000) }), { class: "soft" })] : []),
    ...(stop.sure ? [] : [element("p", word("unsure"), { class: "bad" })]),
    element("p", word("bank"), { class: "note" }),
  ], { class: "stopped" })];
}

function stopping(back) {
  clearTimeout(timer);
  turn += 1;
  screen = () => stopping(back);
  stopper(null);
  show(element("section", [
    element("h1", word("stop_ask")), element("p", word("stop_what")),
    ...(stop.needed > 1 ? [element("p", word("stop_again", { n: stop.needed }))] : []),
    element("p", word("bank"), { class: "note" }),
    element("div", [
      button(word("stop_yes"), "halt", async () => {
        await stopEverything();
        last = "";
        await back();
      }),
      button(word("back"), "no", back),
    ], { class: "choose" }),
  ]));
}

async function enter() {
  await login();
  await refresh();
}

let last = "";
async function refresh() {
  clearTimeout(timer);
  const mine = turn += 1;
  const answer = await api("questions", { language });
  if (mine !== turn) return;
  screen = refresh;
  stop = answer.stop;
  const now = JSON.stringify([language, answer.waiting.map((q) => [q.request_id, q.again, q.signed_by, q.presentation.warnings]), answer.recent, stop]);
  if (now !== last || !view.querySelector("[data-open]")) {
    last = now;
    list(answer);
  }
  later();
}

function later() {
  timer = setTimeout(() => refresh().catch((error) => {
    if (error.status) locked(); else timer = setTimeout(() => refresh().catch(locked), 5000);
  }), 2000);
}

function list({ waiting, recent, now }) {
  const parts = [...stopped(), ...waiting.map((question) => asking(question, now))];
  if (!waiting.length && stop.stopped) {
    parts[0].setAttribute("data-open", "");
  } else if (!waiting.length) {
    parts.push(element("section", [element("h1", word("none")), element("p", word("noneWhy"), { class: "soft" })], { "data-open": "" }));
  }
  if (recent.length) {
    parts.push(element("section", [element("h2", word("past")), element("ul", recent.map((one) =>
      element("li", [element("strong", word(one.state)), one.ask], { class: one.state })), { class: "past" })]));
  }
  show(...parts);
  stopper(refresh);
  // What moved under a thumb must not catch its tap.
  const fresh = [...view.querySelectorAll("button")];
  fresh.forEach((one) => { one.disabled = true; });
  setTimeout(() => fresh.forEach(wake), 700);
  document.querySelectorAll(".end").forEach(watch);
}

// The operator's sentence for what a guard has found. It stands above everything else.
function warningsOf({ warnings }, late) {
  if (!warnings.length) return [];
  const time = new Intl.DateTimeFormat("en-IN", { dateStyle: "medium", timeStyle: "short" });
  return [element("div", [
    element("h2", word("warned")),
    ...warnings.flatMap(({ says, since }) => [
      element("p", visible(says)),
      ...(since ? [element("p", word("warned_since", { time: time.format(new Date(since)) }), { class: "soft" })] : []),
    ]),
    element("p", word(late ? "warned_late" : "warned_yes"), { class: "soft" }),
  ], { class: "warned", role: "alert" })];
}

// ---------------------------------------------------- what an agent wants to remember

// Letters without a look of their own, and everything that nobody sees.
const HIDDEN = /(?![\u200c\u200d])[\p{C}\p{Default_Ignorable_Code_Point}\u2800]/gu;
const code = (char) => `[U+${char.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}]`;
const FOREIGN = /[\p{Script=Cyrillic}\p{Script=Greek}]/gu;

// A text with its lines, and with what could mislead put in words: empty lines that push
// the rest off the screen, and a letter that only looks like one of ours.
function shown(value, most = 3) {
  const gaps = new RegExp(`[^\\S\\n]{${most + 1},}`, "gu");
  return value
    .replace(/(?:[^\S\n]*\n){4,}/gu, (run) => `\n[${word("lines", { n: run.split("\n").length - 2 })}]\n`)
    .replace(gaps, (run) => ` [${word("spaces", { n: [...run].length })}] `)
    .replace(/[\p{L}\p{M}\p{N}]+/gu, (one) => (/\p{Script=Latin}/u.test(one) ? one.replace(FOREIGN, (char) => char + code(char)) : one))
    .replace(HIDDEN, (char) => (char === "\n" ? char : code(char)));
}

const memoryOf = ({ action, parameters: { body } }) =>
  (action === "channel.write" && body && Object.keys(body).sort().join() === "entry,text,was" && typeof body.entry === "string"
    && [body.text, body.was].every((one) => one === null || typeof one === "string") ? body : null);

// All of the new text. Of the old one, from the first word that differs to the last: what
// is left out stands in the new text, word for word.
function textsOf({ text: now, was }) {
  const box = (...parts) => element("div", parts, { class: "text" });
  const head = (name) => element("h2", word(name));
  if (now === null) return [head("until_now"), box(element("del", shown(was))), element("p", word("gone"), { class: "note" })];
  if (was === null) return [element("p", word("not_yet"), { class: "soft" }), head("new_text"), box(shown(now))];
  const [old, fresh] = [was, now].map((one) => one.split(/(\s+)/u));
  const most = Math.min(old.length, fresh.length);
  let start = 0;
  while (start < most && old[start] === fresh[start]) start += 1;
  let end = 0;
  while (end < most - start && old.at(-1 - end) === fresh.at(-1 - end)) end += 1;
  const cut = (list) => [list.slice(0, start), list.slice(start, list.length - end), list.slice(list.length - end)];
  const [before, gone, after] = cut(old);
  const [from, come, to] = cut(fresh).map((part) => part.join(""));
  const near = old.length > 160 ? 24 : old.length; // words and the gaps between them
  const left = before.length > near || after.length > near;
  return [
    head("until_now"),
    box(before.length > near ? "\u2026 " : "", shown(before.slice(-near).join("")), element("del", shown(gone.join(""), 1)),
      shown(after.slice(0, near).join("")), after.length > near ? " \u2026" : ""),
    ...(left ? [element("p", word("rest"), { class: "soft" })] : []),
    head("new_text"), box(shown(from), element("ins", shown(come, 1)), shown(to)),
  ];
}

const read = new Set();
const ends = new WeakMap(); // the end of a text, and the action that it is in
function watch(end) {
  const place = end.closest("section");
  const choose = place.querySelector(".choose");
  // The buttons lie over the text. What is behind them was not on the screen.
  const hidden = `0px 0px -${choose.offsetHeight}px 0px`;
  new IntersectionObserver(([{ isIntersecting }], observer) => {
    if (!isIntersecting) return;
    observer.disconnect();
    read.add(ends.get(end));
    const yes = choose.querySelector(".yes");
    unread.delete(yes);
    yes.disabled = false;
    choose.querySelector(".first")?.remove();
  }, { rootMargin: hidden }).observe(end);
}

function asking(question, now) {
  const { presentation, action } = question;
  const labels = Object.fromEntries(presentation.signed.map(([name, label]) => [name, label]));
  const names = Object.keys(action.parameters);
  const order = new Set([...presentation.signed.map(([name]) => name).filter((name) => names.includes(name)), ...names]);
  // The values come from what gets signed, not from the text around it.
  const signed = [...order].map((name) => [name, labels[name] ?? visible(name), formed(presentation.forms[name], action.parameters[name])]);
  const said = presentation.said.filter(([name]) => !names.includes(name));
  const main = presentation.main.map((name) => [...signed, ...said].find((row) => row[0] === name)).filter(Boolean);
  const pairs = (list) => rows(list.map(([, label, value]) => [label, value]));
  const facts = [
    element("h2", word("signs")), pairs(signed),
    ...(said.length ? [element("h2", word("said")), pairs(said)] : []),
    rows([[word("agent"), visible(action.subject_key_id)]]),
  ];
  const minutes = Math.max(1, Math.round((question.expires_at - now) / 60));
  const missing = question.needed - question.signed_by.length;
  const decide = (decision) => async () => {
    clearTimeout(timer);
    turn += 1;  // a look that is on its way must not redraw this either
    try {
      await answer(question, decision);
    } catch (error) {
      if (error.status !== 401) later();
      throw error;
    }
    last = "";
    await refresh();
  };
  const late = presentation.warnings.length && question.again.includes("APPROVAL_FINDINGS_MISMATCH");
  const no = button(presentation.no, "no", decide("DENY"));
  const yes = button(presentation.yes, "yes", decide("APPROVE"));
  const memory = memoryOf(action);
  const what = memory && canonical(action);
  const first = memory && !question.yours && !read.has(what);
  const end = element("div", null, first ? { class: "end" } : {});
  ends.set(end, what);
  if (first) unread.add(yes);
  const details = element("details", [element("summary", word("all")), ...facts]);
  return element("section", [
    element("h1", presentation.ask),
    ...warningsOf(presentation, late),
    ...(question.again && !late ? [element("p", word("retry"), { class: "bad" }), element("p", question.again, { class: "soft" })] : []),
    ...(question.signed_by.length ? [element("p", word("signed", { names: question.signed_by.join(", ") }), { class: "yes-said" })] : []),
    ...(question.yours ? [element("p", word("waits", { n: Math.max(1, missing) }), { class: "note" })]
      : presentation.note ? [element("p", presentation.note, { class: "note" })] : []),
    ...(memory ? [...textsOf(memory), end, details]
      // Without a short list everything is open.
      : main.length ? [pairs(main), details] : facts),
    element("p", [
      minutes < 120 ? word("left", { n: minutes }) : word("hours", { n: Math.floor(minutes / 60) }),
      ...(question.needed > 1 ? [". " + word("needed", { n: question.needed })] : []),
    ], { class: "soft" }),
    element("div", question.yours ? [no] : [...(first ? [element("p", word("read_first"), { class: "soft first" })] : []), yes, no], { class: "choose" }),
  ], { "data-open": question.request_id });
}

// ------------------------------------------------------------------------ start

// Conveniences only: a browser may forget them.
function remembered(name) {
  try { return localStorage.getItem(name); } catch { return null; }
}

function remember(name, value) {
  try { if (value === null) localStorage.removeItem(name); else localStorage.setItem(name, value); } catch { /* then not */ }
}

function languages() {
  document.documentElement.lang = WORDS[language].lang;
  document.getElementById("languages").replaceChildren(...Object.entries(WORDS).map(([name, words]) =>
    element("button", words.name, { type: "button", lang: words.lang, "aria-pressed": String(name === language), onclick: () => {
      language = name;
      remember("language", name);
      languages();
      Promise.resolve(screen()).catch(locked);
    } })));
}

async function start() {
  languages();
  ({ organisation, stop } = await api("hello"));
  document.getElementById("organisation").textContent = organisation;
  document.title = organisation;
  const code = /^#enrol=([\w-]+)$/.exec(location.hash)?.[1];
  if (code) enrolling(code); else locked();
}

const begin = () => start().catch((error) => show(element("section", element("h1", spoken(error)))));
addEventListener("hashchange", () => { if (location.hash) begin(); });
begin();
