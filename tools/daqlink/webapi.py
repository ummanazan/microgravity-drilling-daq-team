"""Connect tab, "Card on the Teensy": list sessions, download one, send the sensor config (logger 0.4.0).

Everything goes through the Connect tab's open USB connection (link.AcquisitionLink on the dashboard's
SerialAcquisition), so the port is never opened twice. One card job at a time. The PC side only ever sends
the allowlisted requests of tools/daqlink/proto.py; the Teensy refuses everything else anyway.
"""
import threading
from pathlib import Path

from tools import daqconfig

from . import download as dl
from .client import CardClient, CommandError, CommandTimeout
from .link import AcquisitionLink


class CardError(ValueError):
    """A plain message for the page (HTTP 400)."""


class CardBusy(RuntimeError):
    """Another card job is running (HTTP 409)."""


class CardService:
    def __init__(self, acquisition, data_dir, project_text):
        """acquisition() -> the SerialAcquisition; data_dir() -> the app's data folder (downloads go next to it,
        download.sessions_dir); project_text(project_id) -> the DAQCONFIG.TXT text for a project."""
        self.acquisition = acquisition
        self.data_dir = data_dir
        self.project_text = project_text
        self.lock = threading.Lock()
        self.job = None
        self.sessions_cache = None
        self.config_result = None
        self.busy = None

    def sessions_dir(self):
        return dl.sessions_dir(self.data_dir())

    def availability(self):
        """(available, commands, reason)."""
        acq = self.acquisition()
        if acq.state in {'DISCONNECTED', 'ERROR'} or not acq.definition:
            return False, None, 'Connect the Teensy above first (the card commands use the same USB connection).'
        commands = acq.commands()
        if not commands:
            return False, None, (f"{acq.definition.get('firmware')} accepts no PC commands; logger firmware 0.4.0 or "
                                 'later is needed. Until then, copy sessions off the card with a card reader.')
        if not commands['enabled']:
            return False, commands, ('The logger switched its command channel off this boot (its request parser failed '
                                     'the boot self-test). Logging is not affected. Reflash the verified build.')
        return True, commands, ''

    def state(self):
        available, commands, reason = self.availability()
        job = self.job.snapshot() if self.job else None
        return {'available': available, 'reason': reason, 'commands': commands, 'busy': self.busy,
                'sessions_dir': str(self.sessions_dir()), 'sessions': self.sessions_cache, 'job': job,
                'config': self.config_result}

    def _client(self):
        available, _, reason = self.availability()
        if not available:
            raise CardError(reason)
        return CardClient(AcquisitionLink(self.acquisition()))

    def _begin(self, what):
        with self.lock:
            if self.busy or (self.job and self.job.status == 'running'):
                raise CardBusy('Another card command is running; wait for it or cancel the download.')
            self.busy = what

    def _end(self):
        with self.lock:
            self.busy = None

    def list_sessions(self):
        self._begin('listing sessions')
        try:
            client = self._client()
            try:
                listing = client.sessions()
            finally:
                client.close()
        except (CommandError, CommandTimeout) as error:
            raise CardError(f'The Teensy did not list its sessions: {error}') from None
        finally:
            self._end()
        root = self.sessions_dir()
        for s in listing['sessions']:
            receipt = dl._load_receipt(Path(root) / s['name'])
            s['downloaded'] = bool(receipt.get('complete')) and receipt.get('bytes') == s['bytes']
        self.sessions_cache = listing
        return self.state()

    def start_download(self, session):
        if not isinstance(session, str) or not dl.proto.SESSION.match(session):
            raise CardError('Choose a session from the list (S#####_xxxxxxxx).')
        self._begin('starting a download')
        try:
            client = self._client()
            self.job = dl.DownloadJob(client, session, self.sessions_dir(), on_finish=self._finished).start()
        finally:
            self._end()
        return self.state()

    def _finished(self, job):
        job.client.close()
        if job.status == 'done' and self.sessions_cache:
            for s in self.sessions_cache['sessions']:
                if s['name'] == job.session:
                    s['downloaded'] = True

    def cancel(self):
        if self.job and self.job.status == 'running':
            self.job.cancel.set()
        return self.state()

    def send_config(self, project_id):
        text = self.project_text(project_id)
        data = text.encode('ascii')
        check = daqconfig.evaluate('PRESENT', data[:daqconfig.MAX_FILE_BYTES + 1], 'default')
        self._begin('sending the sensor config')
        try:
            client = self._client()
            try:
                reply = client.put_config(data)
            finally:
                client.close()
        except (CommandError, CommandTimeout) as error:
            raise CardError(f'The Teensy did not take the file: {error}') from None
        finally:
            self._end()
        self.config_result = {'project': project_id, 'bytes': len(data),
                              'pc_check': {'used': check['from_file'], 'reason': check['reason_text'],
                                           'problems': daqconfig.problem_lines(check['problems'])},
                              'teensy': reply}
        return self.state()
