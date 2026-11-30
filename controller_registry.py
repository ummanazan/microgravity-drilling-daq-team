"""Explicit controller providers; virtual motion and passive serial never silently substitute."""
from typing import Protocol, runtime_checkable
from virtual_controller import VirtualController
from serial_acquisition import SerialAcquisition

@runtime_checkable
class Controller(Protocol):
    def snapshot(self): ...
    def command(self,action,params=None): ...
    def close(self): ...

class ControllerRegistry:
    def __init__(self,store,settings,serial_factory=None):
        self._drivers={'virtual':VirtualController(store),
                       'serial':serial_factory(store,settings) if serial_factory else SerialAcquisition(store,settings)}
        if not all(isinstance(driver,Controller) for driver in self._drivers.values()):
            raise TypeError('Controller providers must implement snapshot, command and close')

    def get(self,name):
        if name not in self._drivers: raise ValueError('Unknown controller provider')
        return self._drivers[name]

    def close(self):
        for driver in self._drivers.values():driver.close()
