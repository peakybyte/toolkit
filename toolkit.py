import sys,pathlib,re,json,subprocess
from PySide6.QtWidgets import *
from PySide6.QtCore import Qt,QTimer
from PySide6.QtGui import QIcon
from odparse import current_value
from guard import UNIT, device, write_atomic
P=pathlib.Path

def read(p):
    try:return P(p).read_text().strip()
    except OSError:return ''
def parse(d):
    s=read(d/'pp_od_clk_voltage'); out={}
    for k,sec,tag in [('core','OD_SCLK','SCLK'),('memory','OD_MCLK','MCLK'),('voltage','OD_VDDGFX_OFFSET','VDDGFX_OFFSET')]:
        m=re.search(r'^'+tag+r':\s*(-?\d+)\s*(?:MHz|mV)\s+(-?\d+)\s*(?:MHz|mV)',s,re.M|re.I)
        if not m:raise ValueError('Missing range '+tag)
        lo,hi=map(int,m.groups()); v=current_value(s,sec)
        if not lo<=v<=hi:raise ValueError('Invalid readback '+tag)
        out[k]=(lo,hi,v)
    return out
class Window(QWidget):
    def __init__(self):
        super().__init__();self.d=device();self.r=parse(self.d);self.test_unit=None
        self.setWindowTitle('Peaky Byte | Performance Toolkit v0.3.3');self.resize(1000,740)
        root=QVBoxLayout(self);title=QLabel('PEAKY BYTE  /  PERFORMANCE LAB');title.setStyleSheet('font-size:24px;font-weight:bold;color:#38bdf8');root.addWidget(title)
        tabs = QTabWidget()
        root.addWidget(tabs)
        tune = QWidget()
        tabs.addTab(tune, 'GPU Tuning')
        tl=QVBoxLayout(tune);self.actual=QLabel();tl.addWidget(self.actual);self.inputs={};self.sliders={};f=QFormLayout();tl.addLayout(f)
        for k,(lo,hi,v) in self.r.items():
            spin=QSpinBox();spin.setRange(lo,hi);spin.setValue(v);slider=QSlider(Qt.Orientation.Horizontal);slider.setRange(lo,hi);slider.setValue(v);spin.valueChanged.connect(slider.setValue);slider.valueChanged.connect(spin.setValue);self.inputs[k]=spin;self.sliders[k]=slider;row=QHBoxLayout();row.addWidget(slider);row.addWidget(spin);f.addRow({'core':'GPU max MHz','memory':'VRAM max MHz','voltage':'Voltage offset mV'}[k],row)
        self.synced_values = self.values()
        self.button(tl, 'Reload from driver', self.reload_driver)
        self.profile=QComboBox();self.profile.addItems(['Custom','Stock (known device)','GPU OC','VRAM OC','Undervolt -25 mV']);self.profile.currentTextChanged.connect(self.preset);tl.addWidget(self.profile)
        self.applybtn=self.button(tl,'Apply Overclock — session only',self.apply_overclock)
        self.persistbtn = self.button(tl, 'Apply permanently — Boot SafeGuard', self.persist)
        self.button(tl, 'Check boot service status', self.check_persistent_status)
        self.button(tl, 'Disable boot profile', self.disable_persistent)
        self.testbtn=self.button(tl,'Test profile — 30 seconds',self.test);self.keepbtn=self.button(tl,'Keep profile for session',self.keep);self.keepbtn.setEnabled(False);self.button(tl,'Reset to firmware defaults',self.reset);self.button(tl,'Save JSON profile',self.save);self.button(tl,'Load JSON profile (no apply)',self.load);tl.addStretch()
        self.log=QPlainTextEdit();self.log.setReadOnly(True);self.log.setMaximumHeight(140);root.addWidget(self.log);self.timer=QTimer(self);self.timer.timeout.connect(self.refresh);self.timer.start(1000);self.rollback=QTimer(self);self.rollback.setSingleShot(True);self.rollback.timeout.connect(self.check_test);self.refresh()
    def button(self,l,label,fn):
        b=QPushButton(label);b.clicked.connect(fn);l.addWidget(b);return b
    def run(self,args):
        r=subprocess.run(args,text=True,capture_output=True,timeout=90);self.log.appendPlainText(' '.join(args)+'\n'+r.stdout+r.stderr)
        if r.returncode:raise RuntimeError(r.stderr or 'Command failed')
        return r.stdout
    def helper(self,*args):return self.run(['pkexec','/usr/bin/python3',str(P(__file__).resolve().with_name('helper.py')),*map(str,args)])
    def values(self):return {k:w.value() for k,w in self.inputs.items()}
    @property
    def pending(self):
        return self.test_unit is not None

    def fill(self,a, *, from_driver=False):
        for k,w in self.inputs.items():
            if type(a[k]) is not int or not w.minimum()<=a[k]<=w.maximum() or (not from_driver and k!='voltage' and a[k]==w.minimum()):raise ValueError('Invalid '+k)
        for k,w in self.inputs.items():w.setValue(a[k])
    def preset(self,name):
        a={'Stock (known device)':(2450,1125,0),'GPU OC':(2500,1125,0),'VRAM OC':(2450,1150,0),'Undervolt -25 mV':(2450,1125,-25)}.get(name)
        if a:
            try:self.fill(dict(zip(self.inputs,a)))
            except Exception as e:self.log.appendPlainText(str(e))
    def apply_overclock(self):
        if self.pending:
            QMessageBox.warning(self,'Test active','Keep or reset the current test first.');return
        try:
            a=self.values();self.fill(a)
            if QMessageBox.question(self,'Apply Overclock',f"Apply GPU {a['core']} MHz, VRAM {a['memory']} MHz, offset {a['voltage']} mV? Save work first. No automatic rollback; instability may require reboot.")!=QMessageBox.StandardButton.Yes:return
            self.helper(a['core'],a['memory'],a['voltage'],'manual',self.d.name)
            actual={k:v[2] for k,v in parse(self.d).items()}
            if actual!=a:raise RuntimeError(f'Readback mismatch: {actual}')
            self.refresh();QMessageBox.information(self,'Applied','Driver confirmed the requested values. Stability is not yet verified.')
        except Exception as e:
            self.log.appendPlainText(str(e));QMessageBox.warning(self,'Apply failed',str(e)+'\nCheck driver values and reset if necessary.')
    def persist(self):
        if self.pending:return
        try:
            a=self.values();self.fill(a)
            if QMessageBox.question(self,'Persistent overclock','Use only a thoroughly tested profile. An unstable profile can freeze the machine at boot. Recovery: boot with systemd.mask=peaky-overclock.service. Apply and enable at boot?')!=QMessageBox.StandardButton.Yes:return
            self.helper(a['core'],a['memory'],a['voltage'],'persistent',self.d.name)
            self.refresh()
            actual = {key: value[2] for key, value in parse(self.d).items()}
            if actual != a:
                raise RuntimeError(f'Boot profile saved, but driver readback differs: {actual}')
            QMessageBox.information(self,'Enabled','Profile applied and boot service enabled. Peaky will verify the saved settings after Gaming Mode or Desktop Mode starts. Boot SafeGuard remains armed.')
        except Exception as e:QMessageBox.warning(self,'Failed',str(e)+'\nCheck current GPU settings and boot service status.')
    def check_persistent_status(self):
        try:
            result = subprocess.run(
                ['/usr/bin/systemctl', 'show',
                 '--property=LoadState,UnitFileState,ActiveState,SubState,Result', UNIT],
                capture_output=True, text=True, timeout=3,
            )
            state = dict(line.split('=', 1) for line in result.stdout.splitlines() if '=' in line)
            if state.get('LoadState') == 'not-found':
                message = f'{UNIT} is not installed.'
            else:
                if result.returncode or not state.get('LoadState'):
                    raise RuntimeError(result.stderr.strip() or 'Could not read the service status.')
                message = '\n'.join((
                    UNIT,
                    f"Unit load state: {state['LoadState']}",
                    f"Boot configuration: {state.get('UnitFileState') or 'unknown'}",
                    f"Runtime state: {state.get('ActiveState') or 'unknown'} ({state.get('SubState') or 'unknown'})",
                    f"Last result: {state.get('Result') or 'unknown'}",
                ))
            self.log.appendPlainText(message)
            dialog = QMessageBox(QMessageBox.Icon.Information, 'Boot service status',
                                 message, QMessageBox.StandardButton.Ok, self)
            compare = dialog.addButton('Compare saved profile…', QMessageBox.ButtonRole.ActionRole)
            dialog.exec()
            if dialog.clickedButton() is compare:
                self.compare_boot_profile()
        except (OSError, subprocess.TimeoutExpired, RuntimeError) as error:
            self.log.appendPlainText(str(error))
            QMessageBox.warning(self, 'Boot service status unavailable', str(error))

    def compare_boot_profile(self):
        try:
            profile = json.loads(self.helper('read-boot-profile'))
            if profile is None:
                message = 'No boot profile is saved.'
            else:
                saved = profile['values']
                message = f"Saved for GPU {profile['pci']}: {saved[0]} MHz GPU / {saved[1]} MHz VRAM / {saved[2]} mV"
                if profile['blocked']:
                    message += '\nBoot SafeGuard has blocked this profile.'
                if profile['pci'] == self.d.name:
                    current = [value[2] for value in parse(self.d).values()]
                    message += f'\nLive driver: {current[0]} MHz GPU / {current[1]} MHz VRAM / {current[2]} mV'
                    message += '\nThe saved profile matches the live settings.' if saved == current else (
                        '\nThe saved profile differs from the live settings.'
                    )
                else:
                    message += f'\nThis window is showing GPU {self.d.name}.'
            QMessageBox.information(self, 'Saved boot profile', message)
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            QMessageBox.warning(self, 'Could not compare boot profile', str(error))

    def sync_inputs(self, values=None):
        if values is None:
            values = {key: limits[2] for key, limits in parse(self.d).items()}
        self.fill(values, from_driver=True)
        self.synced_values = values
        self.profile.setCurrentText('Custom')

    def reload_driver(self):
        try:
            self.sync_inputs()
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Driver read failed', str(error))
        self.refresh()

    def disable_persistent(self):
        try:
            self.helper('disable-persistent', self.d.name)
            self.sync_inputs()
            self.refresh()
        except Exception as error:
            QMessageBox.warning(self, 'Disable failed', str(error))

    def test(self):
        if self.pending:
            return
        try:
            values = self.values()
            self.fill(values)
            message = 'Apply for 30 seconds? The system service restores firmware defaults after the test.'
            if QMessageBox.question(self, 'Test profile', message) != QMessageBox.StandardButton.Yes:
                return
            output = self.helper(*values.values(), 'test', self.d.name)
            *_, unit = output.strip().splitlines() or ['']
            if not re.fullmatch(r'peaky-test-[0-9a-f]{32}', unit):
                raise RuntimeError('Unexpected response from the rollback service')
            self.test_unit = unit
            self.keepbtn.setEnabled(True)
            self.rollback.start(30000)
            self.refresh()
        except Exception as error:
            QMessageBox.warning(self, 'Test failed', str(error))

    def check_test(self):
        if not self.pending:
            return
        try:
            result = subprocess.run(
                ['/usr/bin/systemctl', 'show', '--property=ActiveState', '--value',
                 f'{self.test_unit}.timer', f'{self.test_unit}.service'],
                capture_output=True, text=True, timeout=3,
            )
            states = result.stdout.split()
            if 'failed' in states:
                raise RuntimeError('The rollback service failed. Reset the GPU to retry.')
            if any(state in ('active', 'activating', 'deactivating') for state in states):
                self.rollback.start(1000)
                return
            if len(states) != 2 or any(state != 'inactive' for state in states):
                raise RuntimeError('Could not confirm GPU rollback. Check the service or reset the GPU.')
            self.finish_test()
            self.sync_inputs()
        except Exception as error:
            self.log.appendPlainText(str(error))
            QMessageBox.warning(self, 'Rollback status', str(error))

    def finish_test(self):
        self.rollback.stop()
        self.test_unit = None
        self.keepbtn.setEnabled(False)
        self.refresh()

    def keep(self):
        if not self.pending:
            return
        try:
            self.helper('keep-test', self.d.name, self.test_unit.removeprefix('peaky-test-'))
            self.finish_test()
        except Exception as error:
            QMessageBox.warning(self, 'Could not keep profile', str(error))

    def reset(self):
        try:
            self.helper('reset', self.d.name)
            self.finish_test()
            self.sync_inputs()
        except Exception as error:
            self.log.appendPlainText(f'RESET FAILED: {error}')
            QMessageBox.warning(self, 'Reset failed', str(error))

    def save(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Save', 'profile.json', 'JSON (*.json)')
        if path:
            try:
                write_atomic(P(path), json.dumps(self.values(), indent=2).encode())
            except OSError as error:
                QMessageBox.warning(self, 'Save failed', str(error))

    def load(self):
        p,_=QFileDialog.getOpenFileName(self,'Load','','JSON (*.json)')
        if p:
            try:self.fill(json.loads(P(p).read_text()))
            except (OSError, ValueError, TypeError, KeyError) as error:
                QMessageBox.warning(self, 'Load failed', str(error))
    def refresh(self):
        try:
            current = {key: limits[2] for key, limits in parse(self.d).items()}
            entered = self.values()
            if entered == current:
                self.synced_values = current
            elif entered == self.synced_values:
                self.sync_inputs(current)
            self.actual.setText(
                f"Driver: GPU max {current['core']} MHz / VRAM max {current['memory']} MHz"
                f" / Voltage offset {current['voltage']} mV"
            )
            self.testbtn.setEnabled(not self.pending)
        except (OSError, ValueError) as error:
            self.actual.setText(f'Driver values unavailable ({error})')
            self.testbtn.setEnabled(False)
        self.applybtn.setEnabled(self.testbtn.isEnabled())
        self.persistbtn.setEnabled(self.testbtn.isEnabled())
if __name__=='__main__':
    app=QApplication(sys.argv);app.setStyle('Fusion');app.setStyleSheet('QWidget{background:#202733;color:#e5e7eb;font-size:14px} QPushButton,QSpinBox,QComboBox{background:#303c4d;padding:6px} QPushButton:disabled{color:#687587} QTabBar::tab{padding:12px} QPlainTextEdit{background:#111827}')
    app.setWindowIcon(QIcon(str(P(__file__).resolve().with_name('peaky-logo.jpg'))))
    try:w=Window();w.show();sys.exit(app.exec())
    except Exception as e:QMessageBox.critical(None,'Toolkit',str(e));sys.exit(1)
