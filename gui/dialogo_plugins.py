"""
gui/dialogo_plugins.py — Ventana 'Administrar plugins'.

Permite instalar paquetes .7z, habilitar / deshabilitar los plugins instalados
y eliminarlos. Los cambios de habilitacion se aplican al pulsar Aceptar.
"""
import os

from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QListWidget, QListWidgetItem, QLabel,
    QPushButton, QMessageBox, QDialogButtonBox
)

from core.plugin_manager import PluginManager, PluginError


class DialogoPlugins(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        from core.i18n import t
        self.manager = PluginManager.instancia()
        self.setWindowTitle(t("Administrar plugins"))
        self.setMinimumSize(520, 400)

        layout = QVBoxLayout(self)

        self.lista = QListWidget()
        self.lista.setIconSize(QSize(32, 32))
        self.lista.currentItemChanged.connect(self._actualizar_descripcion)
        layout.addWidget(self.lista, 1)

        self.lbl_descripcion = QLabel()
        self.lbl_descripcion.setWordWrap(True)
        self.lbl_descripcion.setMinimumHeight(48)
        self.lbl_descripcion.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(self.lbl_descripcion)

        self.lbl_vacio = QLabel(t("No hay plugins instalados."))
        self.lbl_vacio.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.lbl_vacio)

        fila = QHBoxLayout()
        self.btn_instalar = QPushButton(QIcon("gui/iconos/add.png"), t("Instalar plugin..."))
        self.btn_instalar.clicked.connect(self._instalar)
        self.btn_eliminar = QPushButton(QIcon("gui/iconos/bin.png"), t("Eliminar"))
        self.btn_eliminar.clicked.connect(self._eliminar)
        fila.addWidget(self.btn_instalar)
        fila.addWidget(self.btn_eliminar)
        fila.addStretch(1)

        botones = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        botones.button(QDialogButtonBox.StandardButton.Ok).setText(t("Aceptar"))
        botones.button(QDialogButtonBox.StandardButton.Cancel).setText(t("Cancelar"))
        botones.accepted.connect(self._aceptar)
        botones.rejected.connect(self.reject)
        fila.addWidget(botones)
        layout.addLayout(fila)

        # Estado pendiente (se aplica al aceptar): id -> habilitado
        self._pendiente = {pid: info.habilitado for pid, info in self.manager.plugins.items()}
        self._recargar_lista()

    # ----------------------------------------------------------------- lista
    def _recargar_lista(self, seleccionar=None):
        from core.i18n import t
        self.lista.blockSignals(True)
        self.lista.clear()
        infos = sorted(self.manager.plugins.values(), key=lambda p: p.nombre_local().lower())
        for info in infos:
            texto = f"{info.nombre_local()}   v{info.version}"
            if info.autor:
                texto += f"   -   {info.autor}"
            if info.error:
                texto += f"   [{t('error')}]"
            item = QListWidgetItem(QIcon(info.ruta_icono) if info.ruta_icono else QIcon(), texto)
            item.setData(Qt.ItemDataRole.UserRole, info.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            marcado = self._pendiente.get(info.id, info.habilitado)
            item.setCheckState(Qt.CheckState.Checked if marcado else Qt.CheckState.Unchecked)
            if info.error:
                item.setToolTip(info.error)
            self.lista.addItem(item)
            if seleccionar and info.id == seleccionar:
                self.lista.setCurrentItem(item)
        self.lista.blockSignals(False)
        vacio = self.lista.count() == 0
        self.lbl_vacio.setVisible(vacio)
        self.lista.setVisible(not vacio)
        if self.lista.currentItem() is None and not vacio:
            self.lista.setCurrentRow(0)
        self._actualizar_descripcion()

    def _guardar_marcas(self):
        for i in range(self.lista.count()):
            item = self.lista.item(i)
            pid = item.data(Qt.ItemDataRole.UserRole)
            self._pendiente[pid] = item.checkState() == Qt.CheckState.Checked

    def _actualizar_descripcion(self, *args):
        from core.i18n import t
        item = self.lista.currentItem()
        self.btn_eliminar.setEnabled(item is not None)
        if item is None:
            self.lbl_descripcion.setText("")
            return
        info = self.manager.plugins.get(item.data(Qt.ItemDataRole.UserRole))
        if info is None:
            self.lbl_descripcion.setText("")
            return
        partes = [info.descripcion_local() or ""]
        if info.atajo:
            if self.manager.atajo_en_conflicto(info):
                partes.append(t("Atajo {letra}: no disponible (lo usa el programa).").format(letra=info.atajo))
            else:
                partes.append(t("Atajo: {letra}").format(letra=info.atajo))
        if info.error:
            partes.append(t("Ultimo error:") + " " + info.error)
        self.lbl_descripcion.setText("\n".join(p for p in partes if p))

    # ------------------------------------------------------------- acciones
    def _instalar(self):
        from core.i18n import t
        from gui.dialogo_archivo import DialogoArchivo
        dialogo = DialogoArchivo(
            self, modo="abrir", directorio=os.path.expanduser("~"),
            filtros=[(t("Plugin de pyDCE"), "*.7z")],
            titulo=t("Instalar plugin")
        )
        if dialogo.exec() != QDialog.DialogCode.Accepted:
            return
        ruta = dialogo.ruta_seleccionada()
        if not ruta or not os.path.isfile(ruta):
            return

        try:
            info = self.manager.validar_paquete(ruta)
        except PluginError as e:
            QMessageBox.warning(self, t("Instalar plugin"),
                                t("El archivo no es un plugin valido de pyDCE.") + f"\n\n{e}")
            return

        if info.id in self.manager.plugins:
            actual = self.manager.plugins[info.id]
            r = QMessageBox.question(
                self, t("Instalar plugin"),
                t("El plugin \"{nombre}\" ya esta instalado (v{actual}). Reemplazarlo por la v{nueva}?").format(
                    nombre=info.nombre_local(), actual=actual.version, nueva=info.version))
            if r != QMessageBox.StandardButton.Yes:
                return

        aviso = QMessageBox(self)
        aviso.setIcon(QMessageBox.Icon.Warning)
        aviso.setWindowTitle(t("Instalar plugin"))
        aviso.setText(t("Un plugin ejecuta codigo en tu equipo con tus permisos de usuario. "
                        "Instala solo plugins de fuentes confiables.") + "\n\n"
                      + f"{info.nombre_local()}  v{info.version}" + (f"  -  {info.autor}" if info.autor else ""))
        aviso.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        aviso.button(QMessageBox.StandardButton.Yes).setText(t("Instalar"))
        aviso.button(QMessageBox.StandardButton.No).setText(t("Cancelar"))
        if aviso.exec() != QMessageBox.StandardButton.Yes:
            return

        self._guardar_marcas()
        try:
            nuevo = self.manager.instalar(ruta)
        except (PluginError, OSError) as e:
            QMessageBox.warning(self, t("Instalar plugin"), t("No se pudo instalar el plugin.") + f"\n\n{e}")
            return

        self._pendiente[nuevo.id] = False
        if self.manager.atajo_en_conflicto(nuevo):
            QMessageBox.information(
                self, t("Instalar plugin"),
                t("El atajo {letra} del plugin no se usara porque ya lo usa el programa.").format(letra=nuevo.atajo))
        self._recargar_lista(seleccionar=nuevo.id)

    def _eliminar(self):
        from core.i18n import t
        item = self.lista.currentItem()
        if item is None:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        info = self.manager.plugins.get(pid)
        if info is None:
            return
        r = QMessageBox.question(self, t("Eliminar"),
                                 t("Eliminar el plugin \"{nombre}\"?").format(nombre=info.nombre_local()))
        if r != QMessageBox.StandardButton.Yes:
            return
        self._guardar_marcas()
        self.manager.eliminar(pid)
        self._pendiente.pop(pid, None)
        self._recargar_lista()

    def _aceptar(self):
        from core.i18n import t
        self._guardar_marcas()
        ids = [pid for pid, on in self._pendiente.items() if on and pid in self.manager.plugins]
        self.manager.establecer_habilitados(ids)
        fallidos = [self.manager.plugins[pid] for pid in ids
                    if pid in self.manager.plugins and not self.manager.plugins[pid].habilitado]
        if fallidos:
            detalle = "\n".join(f"- {p.nombre_local()}: {p.error}" for p in fallidos)
            QMessageBox.warning(self, t("Plugins"), t("No se pudieron habilitar estos plugins:") + "\n\n" + detalle)
        self.accept()
