import ipaddress
import json
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import zlib
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

APP = 'Voxel Wi-Fi Utility'
DEFAULT_HOST, DEFAULT_PORT, BLOCK = '192.168.0.220', 8899, 4112
MAX_REMOTE_FILENAME = 48


def settings_file():
    p = Path(os.environ.get('APPDATA', str(Path.home()))) / 'VoxelWiFiUtility'
    p.mkdir(parents=True, exist_ok=True)
    return p / 'settings.json'


def load_settings():
    try:
        return json.loads(settings_file().read_text(encoding='utf-8'))
    except Exception:
        return {'host': DEFAULT_HOST, 'port': DEFAULT_PORT}


def is_local_or_private_host(host):
    """Return True when host resolves to loopback, link-local, or RFC1918."""
    candidate = host.strip()
    if candidate.startswith('[') and candidate.endswith(']'):
        candidate = candidate[1:-1]
    try:
        addr = ipaddress.ip_address(candidate)
        return bool(
            addr.is_loopback
            or addr.is_link_local
            or addr.is_private
        )
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(candidate, None, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return False
    for info in infos:
        try:
            addr = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if addr.is_loopback or addr.is_link_local or addr.is_private:
            return True
    return False


def find_gx_converter():
    exe = shutil.which('gx-converter')
    if exe:
        return exe

    roots = []
    for key in ('APPDATA', 'LOCALAPPDATA'):
        base = os.environ.get(key)
        if base:
            roots.append(Path(base) / 'Python')
    roots.append(Path.home() / 'AppData' / 'Roaming' / 'Python')
    roots.append(Path.home() / 'AppData' / 'Local' / 'Python')

    seen = set()
    for root in roots:
        if not root.is_dir():
            continue
        for scripts_dir in root.glob('Python*/Scripts'):
            key = str(scripts_dir.resolve()) if scripts_dir.exists() else str(scripts_dir)
            if key in seen:
                continue
            seen.add(key)
            for candidate in (scripts_dir / 'gx-converter.exe', scripts_dir / 'gx-converter'):
                if candidate.is_file():
                    return str(candidate)
    return None


class SocketReader:
    """Buffered reader so command parsing never discards bytes received early."""

    def __init__(self, sock):
        self.sock = sock
        self.buffer = bytearray()

    def read_match(self, pattern, timeout, description):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            match = pattern.search(self.buffer)
            if match:
                result = bytes(self.buffer[:match.end()])
                del self.buffer[:match.end()]
                return result, match
            remaining = max(0.1, deadline - time.monotonic())
            self.sock.settimeout(min(2.0, remaining))
            try:
                chunk = self.sock.recv(8192)
                if not chunk:
                    raise ConnectionError(f'Printer closed the connection while waiting for {description}.')
                self.buffer.extend(chunk)
                if len(self.buffer) > 131072:
                    raise RuntimeError(f'Unexpectedly large printer response while waiting for {description}.')
            except socket.timeout:
                continue
        tail = self.buffer.decode('latin-1', 'replace').strip()
        raise TimeoutError(
            f'Timed out waiting for {description}. Printer response: {tail[-500:] or "(no response received)"}'
        )

    def command(self, command_text, timeout=15):
        self.sock.sendall(('~' + command_text.strip() + '\r\n').encode('ascii'))
        pattern = re.compile(rb'(?im)(?:^|\r?\n)ok[ \t]*(?:\r?\n|$)')
        response, _ = self.read_match(pattern, timeout, f'response to {command_text}')
        return response

    def block_ack(self, block_number, timeout=30):
        ack_pattern = re.compile(rb'(?i)N\s*(\d+)\s+ok\.?')
        error_pattern = re.compile(rb'(?i)(?:\berror\b|\bfailed\b|not enough space|not aviable)')
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ack = ack_pattern.search(self.buffer)
            err = error_pattern.search(self.buffer)
            if err and (not ack or err.start() < ack.start()):
                raw = bytes(self.buffer).decode('latin-1', 'replace').strip()
                self.buffer.clear()
                raise RuntimeError(f'Printer rejected block {block_number}: {raw[-500:]}')
            if ack:
                received_number = int(ack.group(1))
                result = bytes(self.buffer[:ack.end()])
                del self.buffer[:ack.end()]
                if received_number != block_number:
                    raise RuntimeError(
                        f'Unexpected block acknowledgement: expected N{block_number:04d}, '
                        f'received N{received_number}. Response: '
                        + result.decode('latin-1', 'replace').strip()[-300:]
                    )
                return result
            remaining = max(0.1, deadline - time.monotonic())
            self.sock.settimeout(min(2.0, remaining))
            try:
                chunk = self.sock.recv(8192)
                if not chunk:
                    raise ConnectionError(
                        f'Printer closed the connection while waiting for block {block_number}.'
                    )
                self.buffer.extend(chunk)
            except socket.timeout:
                continue
        tail = self.buffer.decode('latin-1', 'replace').strip()
        raise TimeoutError(
            f'Timed out waiting for acknowledgement of block {block_number}. '
            f'Printer response: {tail[-500:] or "(no response received)"}'
        )


def make_legacy_packet(block_number, payload):
    """Build a legacy 4,112-byte frame; zero-pad the final short payload.

    The header retains the real payload length and CRC, while the data area is
    always 4,096 bytes. Older Adventurer 3 firmware expects fixed-size frames.
    """
    if not 0 < len(payload) <= 4096:
        raise ValueError('Legacy packet payload must contain 1 to 4096 bytes.')
    header = (
        b'\x5a\x5a\xa5\xa5'
        + block_number.to_bytes(4, 'big')
        + len(payload).to_bytes(4, 'big')
        + (zlib.crc32(payload) & 0xffffffff).to_bytes(4, 'big')
    )
    return header + payload + (b'\x00' * (4096 - len(payload)))


def convert(source, output, log):
    exe = find_gx_converter()
    if not exe:
        raise RuntimeError(
            'gx-converter was not found. Install it in Command Prompt with:\n'
            'py -m pip install gx-converter\n\nThen restart this app.'
        )
    log('Converting G-code to GX...')
    r = subprocess.run(
        [exe, str(source), '--output', str(output)],
        capture_output=True,
        text=True,
        timeout=600,
    )
    if r.returncode or not output.exists() or output.stat().st_size == 0:
        raise RuntimeError('GX conversion failed:\n' + (r.stderr or r.stdout or 'No details returned.'))
    log(f'Created {output.name} ({output.stat().st_size:,} bytes).')


def upload(gx, host, port, log, progress, start_print=False, on_control_acquired=None, on_control_released=None):
    size, name = gx.stat().st_size, gx.name
    if not name.isascii() or any(c in name for c in '\r\n/\\'):
        raise RuntimeError('Use an ASCII-only output filename without slashes.')
    if len(name) > MAX_REMOTE_FILENAME:
        raise RuntimeError(
            f'Output filename is too long for the printer ({len(name)} characters). '
            f'Use at most {MAX_REMOTE_FILENAME} ASCII characters, including the .gx extension.'
        )
    log(f'Connecting to {host}:{port}...')
    with socket.create_connection((host, port), timeout=10) as sock:
        reader = SocketReader(sock)
        control_acquired = False
        log('Requesting printer control...')
        r = reader.command('M601 S1', 15)
        control_reply = r.decode('latin-1', 'replace').strip()
        log('Printer: ' + (control_reply[:500] or '(no response text)'))
        lower_reply = control_reply.lower()
        if 'control failed' in lower_reply:
            raise RuntimeError(
                'The printer refused the control session (Control Failed). '
                'Close FlashPrint and any other printer utility, then retry.'
            )
        if 'control success' not in lower_reply:
            raise RuntimeError(
                'The printer did not explicitly confirm control ownership. Upload stopped. '
                'Printer response: ' + (control_reply or '(no response text)')
            )
        control_acquired = True
        if on_control_acquired:
            on_control_acquired(reader)
        try:
            remote = f'0:/user/{name}'
            log(f'Starting upload ({size:,} bytes)...')
            r = reader.command(f'M28 {size} {remote}', 20)
            reply = r.decode('latin-1', 'replace').strip()
            log('Upload request: ' + (reply[:500] or '(no response text)'))
            if 'error' in reply.lower() or 'failed' in reply.lower() or not re.search(r'(?im)(?:^|\n)ok\s*$', reply):
                raise RuntimeError('Printer did not accept M28: ' + (reply or '(no response text)'))

            payload_size = 4096
            total_blocks = (size + payload_size - 1) // payload_size
            log(
                f'Using legacy fixed-size frames: 4,096-byte data areas + 16-byte headers '
                f'({total_blocks:,} blocks).'
            )
            log(
                'Final short block will be zero-padded on the wire; '
                'its header retains the actual file-byte count and CRC.'
            )
            sent = 0
            with gx.open('rb') as f:
                for block_number in range(total_blocks):
                    payload = f.read(payload_size)
                    if not payload:
                        raise RuntimeError(f'Unexpected end of GX file at block {block_number}.')
                    sock.sendall(make_legacy_packet(block_number, payload))
                    reader.block_ack(block_number, timeout=30)
                    sent += len(payload)
                    progress(int(sent * 100 / size))
                    if block_number == 0 or (block_number + 1) % 100 == 0 or sent >= size:
                        log(f'Uploaded {sent:,} of {size:,} bytes ({sent * 100 / size:.1f}%).')
                if f.read(1):
                    raise RuntimeError('GX file changed during transfer; more bytes remained than expected.')

            log('All data blocks acknowledged. Finalizing with M29...')
            r = reader.command('M29', 45)
            reply = r.decode('latin-1', 'replace').strip()
            log('Printer final response: ' + (reply[:500] or '(no response text)'))
            if any(x in reply.lower() for x in ('error', 'not aviable', 'fail')):
                raise RuntimeError('Printer reported an upload error: ' + reply)

            if start_print:
                # Allow older Voxel firmware to finish closing/flushing the file.
                log('Waiting 3 seconds before preparing the print...')
                time.sleep(3)
                log('Selecting uploaded file for printing...')
                r = reader.command(f'M23 {remote}', 30)
                select_reply = r.decode('latin-1', 'replace').strip()
                log('Printer file selection: ' + (select_reply[:500] or '(no response text)'))
                if any(x in select_reply.lower() for x in ('error', 'not found', 'failed', 'cannot open')):
                    raise RuntimeError('Printer could not select the uploaded file: ' + select_reply)
                log('Sending M24 to start the print...')
                r = reader.command('M24', 30)
                start_reply = r.decode('latin-1', 'replace').strip()
                log('Printer print-start response: ' + (start_reply[:500] or '(no response text)'))
                if any(x in start_reply.lower() for x in ('error', 'failed', 'cannot')):
                    raise RuntimeError('Printer reported a problem starting the print: ' + start_reply)
                log(
                    'Print-start commands were accepted. '
                    'Check the printer screen to confirm it begins heating/printing.'
                )
        finally:
            if control_acquired:
                try:
                    reader.command('M602', 5)
                except Exception:
                    pass
                if on_control_released:
                    on_control_released()


class App:
    def __init__(self, root):
        self.root = root
        root.title(APP)
        root.geometry('700x520')
        root.minsize(620, 460)
        cfg = load_settings()
        self.host = tk.StringVar(value=cfg.get('host', DEFAULT_HOST))
        self.port = tk.StringVar(value=str(cfg.get('port', DEFAULT_PORT)))
        self.file = tk.StringVar()
        self.start_print = tk.BooleanVar(value=False)
        self.status = tk.StringVar(value='Select a Cura .gcode file.')
        self.pct = tk.IntVar()
        self.events = queue.Queue()
        self.busy = False
        self._control_lock = threading.Lock()
        self._active_reader = None
        self.build()
        root.protocol('WM_DELETE_WINDOW', self.on_close)
        root.after(100, self.poll)

    def build(self):
        m = ttk.Frame(self.root, padding=14)
        m.pack(fill='both', expand=True)
        ttk.Label(m, text=APP, font=('Segoe UI', 17, 'bold')).pack(anchor='w')
        ttk.Label(
            m,
            text='Convert Cura G-code to GX format and upload it to your Monoprice Voxel.',
            wraplength=650,
        ).pack(anchor='w', pady=(2, 12))
        p = ttk.LabelFrame(m, text='Printer connection', padding=10)
        p.pack(fill='x', pady=6)
        ttk.Label(p, text='IP address').grid(row=0, column=0, sticky='w')
        ttk.Entry(p, textvariable=self.host, width=22).grid(row=0, column=1, padx=8)
        ttk.Label(p, text='Port').grid(row=0, column=2)
        ttk.Entry(p, textvariable=self.port, width=8).grid(row=0, column=3, padx=8)
        ttk.Button(p, text='Save address', command=self.save).grid(row=0, column=4, padx=8)
        ttk.Label(
            p,
            text='Initial address: 192.168.0.220 : 8899. Saved for future sessions.',
            foreground='#555',
        ).grid(row=1, column=0, columnspan=5, sticky='w', pady=(8, 0))
        f = ttk.LabelFrame(m, text='G-code file', padding=10)
        f.pack(fill='x', pady=6)
        ttk.Entry(f, textvariable=self.file).pack(side='left', fill='x', expand=True)
        ttk.Button(f, text='Browse...', command=self.browse).pack(side='left', padx=(8, 0))
        a = ttk.Frame(m)
        a.pack(fill='x', pady=8)
        self.go = ttk.Button(a, text='Convert and upload', command=self.start)
        self.go.pack(side='left')
        ttk.Button(a, text='Open output folder', command=self.open_folder).pack(side='left', padx=8)
        ttk.Checkbutton(
            m,
            text='Start printing automatically after a successful upload',
            variable=self.start_print,
        ).pack(anchor='w', pady=(0, 4))
        ttk.Progressbar(m, variable=self.pct, maximum=100).pack(fill='x', pady=6)
        ttk.Label(m, textvariable=self.status, wraplength=650).pack(anchor='w')
        lf = ttk.LabelFrame(m, text='Activity', padding=8)
        lf.pack(fill='both', expand=True, pady=6)
        self.logbox = tk.Text(lf, height=12, wrap='word', state='disabled', font=('Consolas', 9))
        sb = ttk.Scrollbar(lf, command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=sb.set)
        self.logbox.pack(side='left', fill='both', expand=True)
        sb.pack(side='right', fill='y')
        ttk.Label(
            m,
            text='Printing is optional. Leave the checkbox clear to upload only.',
            foreground='#8a4b08',
        ).pack(anchor='w')

    def addlog(self, msg):
        self.logbox.configure(state='normal')
        self.logbox.insert('end', msg + '\n')
        self.logbox.see('end')
        self.logbox.configure(state='disabled')

    def save(self):
        try:
            h = self.host.get().strip()
            p = int(self.port.get())
            if not h or not 1 <= p <= 65535:
                raise ValueError
            settings_file().write_text(json.dumps({'host': h, 'port': p}, indent=2), encoding='utf-8')
            self.addlog(f'Saved {h}:{p}')
            self.status.set('Printer address saved.')
        except ValueError:
            messagebox.showerror('Invalid address', 'Enter a host/IP and a port from 1 to 65535.')

    def browse(self):
        x = filedialog.askopenfilename(filetypes=[('G-code files', '*.gcode'), ('All files', '*.*')])
        if x:
            self.file.set(x)

    def open_folder(self):
        x = self.file.get().strip().strip('"')
        folder = str(Path(x).parent) if x else str(Path.home())
        if os.path.isdir(folder):
            os.startfile(folder)

    def set_active_reader(self, reader):
        with self._control_lock:
            self._active_reader = reader

    def clear_active_reader(self):
        with self._control_lock:
            self._active_reader = None

    def release_active_control(self):
        with self._control_lock:
            reader = self._active_reader
            self._active_reader = None
        if reader is None:
            return
        try:
            reader.command('M602', 5)
        except Exception:
            pass

    def on_close(self):
        self.release_active_control()
        self.root.destroy()

    def start(self):
        if self.busy:
            return
        src = Path(self.file.get().strip().strip('"'))
        if not src.is_file() or src.suffix.lower() != '.gcode':
            messagebox.showerror('Select a file', 'Please select an existing .gcode file.')
            return
        try:
            port = int(self.port.get())
            host = self.host.get().strip()
            if not host or not 1 <= port <= 65535:
                raise ValueError
        except ValueError:
            messagebox.showerror('Invalid printer address', 'Enter a valid IP/host and port.')
            return
        if not is_local_or_private_host(host):
            if not messagebox.askyesno(
                'Non-local printer address',
                f'{host} does not look like a private LAN address.\n\n'
                'This utility is intended for a printer on your local network. '
                'Do not expose printer port 8899 to the internet.\n\n'
                'Continue only if you are sure this address is your own printer?',
            ):
                return
        do_print = self.start_print.get()
        if do_print and not messagebox.askyesno(
            'Start printing automatically?',
            'After the file uploads, the Voxel will be instructed to start printing.\n\n'
            'Make sure the correct filament is loaded, the build plate is ready, and the '
            'printer area is clear.\n\n'
            'Automatic printing can heat the nozzle and bed. Do not leave the printer '
            'unattended until you confirm heating has started safely.\n\nContinue?',
        ):
            return
        self.save()
        out = src.with_suffix('.gx')
        if len(out.name) > MAX_REMOTE_FILENAME:
            messagebox.showerror(
                'Filename too long',
                f'{out.name} is longer than the {MAX_REMOTE_FILENAME}-character limit '
                'supported for upload. Rename the G-code file to a shorter ASCII name.',
            )
            return
        if out.exists() and not messagebox.askyesno('Replace GX file?', f'{out.name} already exists. Replace it?'):
            return
        self.busy = True
        self.go.configure(state='disabled')
        self.pct.set(0)
        self.status.set('Working...')
        self.addlog(f'Source: {src}')
        threading.Thread(target=self.worker, args=(src, out, host, port, do_print), daemon=True).start()

    def worker(self, src, out, host, port, start_print):
        try:
            convert(src, out, lambda x: self.events.put(('log', x)))
            self.events.put(('log', f'Uploading {out.name} to {host}:{port}...'))
            upload(
                out,
                host,
                port,
                lambda x: self.events.put(('log', x)),
                lambda x: self.events.put(('pct', x)),
                start_print,
                on_control_acquired=self.set_active_reader,
                on_control_released=self.clear_active_reader,
            )
            if start_print:
                self.events.put(
                    (
                        'done',
                        f'Upload completed and print-start commands were sent for {out.name}. '
                        'Check the Voxel screen to confirm printing has begun.',
                    )
                )
            else:
                self.events.put(
                    ('done', f'Transfer finished. Verify {out.name} appears in the Voxel file list.')
                )
        except Exception as e:
            self.events.put(('error', str(e)))

    def poll(self):
        try:
            while True:
                k, v = self.events.get_nowait()
                if k == 'log':
                    self.addlog(v)
                elif k == 'pct':
                    self.pct.set(v)
                elif k == 'done':
                    self.busy = False
                    self.go.configure(state='normal')
                    self.status.set(v)
                    self.addlog(v)
                    messagebox.showinfo('Transfer finished', v)
                elif k == 'error':
                    self.busy = False
                    self.go.configure(state='normal')
                    self.status.set('Operation failed.')
                    self.addlog('ERROR: ' + v.replace('\n', ' | '))
                    messagebox.showerror('Operation failed', v)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)


def main():
    root = tk.Tk()
    try:
        if 'vista' in ttk.Style().theme_names():
            ttk.Style().theme_use('vista')
    except Exception:
        pass
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
