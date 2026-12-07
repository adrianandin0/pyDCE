"""
gui/menu_plugins.py — Menu 'Plugins' de la barra principal.

Estructura:
    Administrar plugins...
    ----------------------
    [icono] Plugin habilitado 1
    [icono] Plugin habilitado 2
"""
from PyQt6.QtWidgets import QMenu
from PyQt6.QtGui import QIcon

from core.plugin_manager import PluginManager


class MenuPlugins:
    """Construye el menu de plugins y lo reconstruye cuando cambia el estado de los plugins."""

    def __init__(self, main_window):
        self.main_window = main_window
        self.menu = None
        self.manager = PluginManager.instancia()
        self.manager.plugins_cambiados.connect(self._poblar)

    def crear_menu(self, menu_bar):
        self.menu_bar = menu_bar
        self.retraducir_menu()

    def retraducir_menu(self):
        from core.i18n import t
        if self.menu is not None:
            self.menu_bar.removeAction(self.menu.menuAction())

        self.menu = QMenu(t("Plugins"), self.menu_bar)
        self.menu_bar.addMenu(self.menu)
        # Actualizar la marca del plugin activo y la disponibilidad al abrir el menu
        self.menu.aboutToShow.connect(self._poblar)
        self._poblar()

    def _poblar(self):
        from core.i18n import t
        if self.menu is None:
            return
        self.menu.clear()

        accion_admin = self.menu.addAction(QIcon("gui/iconos/config.png"), t("Administrar plugins..."))
        accion_admin.triggered.connect(self._abrir_administrador)

        habilitados = self.manager.plugins_habilitados()
        if not habilitados:
            return

        self.menu.addSeparator()
        hay_lienzo = getattr(self.main_window, 'lienzo', None) is not None
        activo = self.manager.plugin_activo_id()
        atajos = {pid: letra for letra, pid in self.manager.atajos_activos().items()}

        for info in habilitados:
            icono = QIcon(info.ruta_icono) if info.ruta_icono else QIcon()
            accion = self.menu.addAction(icono, info.nombre_local())
            if info.id in atajos:
                # Solo informativo: el atajo lo procesa el gestor de atajos de una letra
                accion.setText(f"{info.nombre_local()}\t{atajos[info.id]}")
            if info.tipo == "herramienta":
                accion.setCheckable(True)
                accion.setChecked(info.id == activo)
            descripcion = info.descripcion_local()
            if descripcion:
                accion.setToolTip(descripcion)
                accion.setStatusTip(descripcion)
            accion.setEnabled(hay_lienzo)
            accion.triggered.connect(lambda _checked=False, pid=info.id: self.manager.activar(pid))
        self.menu.setToolTipsVisible(True)

    def _abrir_administrador(self):
        from gui.dialogo_plugins import DialogoPlugins
        dlg = DialogoPlugins(self.main_window)
        dlg.exec()
