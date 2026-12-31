// Browser lab: a small Linux VM (v86) running entirely in this tab, with no network.
// Talks to it over the emulated serial port. If the v86 files are not installed
// (scripts/fetch-v86.sh), labAvailable() is false and the app offers a self-checked lab.

const ASSETS = {
  lib: "/v86/libv86.mjs",
  wasm: "/v86/v86.wasm",
  bios: "/v86/seabios.bin",
  vga: "/v86/vgabios.bin",
  linux: "/v86/linux.bin",
};

export async function labAvailable() {
  try {
    const checks = await Promise.all(Object.values(ASSETS).map((u) => fetch(u, { method: "HEAD" })));
    return checks.every((r) => r.ok);
  } catch {
    return false;
  }
}

// One VM per page, reused across labs: booting takes several seconds.
let vm = null;
let term = null;
let buffer = "";
let muted = false; // true while the app runs its own setup or check commands
const waiters = [];

function onByte(byte) {
  const ch = String.fromCharCode(byte);
  if (!muted) term?.write(ch);
  buffer = (buffer + ch).slice(-4000);
  for (const w of [...waiters]) {
    if (w.re.test(buffer)) {
      waiters.splice(waiters.indexOf(w), 1);
      w.resolve(buffer);
    }
  }
}

function waitFor(re, ms) {
  return new Promise((resolve, reject) => {
    if (re.test(buffer)) return resolve(buffer);
    const w = { re, resolve };
    waiters.push(w);
    setTimeout(() => {
      const i = waiters.indexOf(w);
      if (i >= 0) {
        waiters.splice(i, 1);
        reject(new Error("timed out waiting for the lab VM"));
      }
    }, ms);
  });
}

const PROMPT = /[#$%] $/;

// Mounts a terminal in `container` and boots the VM once. Returns when a shell prompt shows.
export async function startLab(container, onStatus) {
  if (!term) {
    term = new window.Terminal({ convertEol: true, cursorBlink: true, fontSize: 14, theme: { background: "#14110f" } });
    const fit = new window.FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(container);
    fit.fit();
    term.onData((d) => vm?.serial0_send(d));
  } else if (term.element && term.element.parentElement !== container) {
    container.appendChild(term.element);
  }
  if (vm) return;
  onStatus?.("Starting the lab computer in your browser…");
  const { V86 } = await import(ASSETS.lib);
  vm = new V86({
    wasm_path: ASSETS.wasm,
    memory_size: 64 * 1024 * 1024,
    vga_memory_size: 2 * 1024 * 1024,
    bios: { url: ASSETS.bios },
    vga_bios: { url: ASSETS.vga },
    bzimage: { url: ASSETS.linux },
    cmdline: "console=ttyS0 tsc=reliable mitigations=off random.trust_cpu=on",
    autostart: true,
    disable_keyboard: true,
    disable_mouse: true,
    disable_speaker: true, // the speaker needs a blob: audio worklet, which the CSP blocks
    // No net_device: the lab computer has no network at all.
  });
  vm.add_listener("serial0-output-byte", onByte);
  const seen = await waitFor(/login: $|[#$%] $/, 120000);
  if (/login: $/.test(seen)) {
    vm.serial0_send("root\n");
    await waitFor(PROMPT, 30000);
  }
  onStatus?.("");
}

let seq = 0;

// Runs a shell snippet and reports whether it exited 0. The marker is built by shell
// arithmetic, so the echoed command line never contains it and can't match by accident.
async function run(snippet, ms = 20000) {
  seq += 1;
  const n = 100000 + Math.floor(Math.random() * 800000);
  const pass = new RegExp(`OBX-${n + seq}-P`);
  const fail = new RegExp(`OBX-${n + seq}-F`);
  buffer = "";
  muted = true; // keep the app's own commands out of the learner's terminal
  try {
    vm.serial0_send(` ( ${snippet} ) >/dev/null 2>&1 && echo OBX-$((${n}+${seq}))-P || echo OBX-$((${n}+${seq}))-F\n`);
    const out = await waitFor(new RegExp(`${pass.source}|${fail.source}`), ms);
    await waitFor(PROMPT, 5000).catch(() => {});
    return pass.test(out);
  } finally {
    muted = false;
    vm.serial0_send("\n"); // a fresh prompt for the learner
  }
}

export async function setupLab(setup) {
  await run(setup, 30000);
  vm.serial0_send(" cd /root/lab 2>/dev/null; clear\n");
}

export async function checkLab(check) {
  return run(check);
}
