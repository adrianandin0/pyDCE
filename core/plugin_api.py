"""
core/plugin_api.py — API publica y estable para complementos (plugins) de pyDCE.

Los plugins solo deberian usar las clases y metodos de este modulo. De esta forma
los cambios internos del programa no rompen los complementos existentes.

Tipos de plugin:
    - PluginTool:   herramienta interactiva sobre el lienzo (mouse / teclado / vista previa
                    y ventana emergente opcional de parametros).
    - PluginAction: accion que se ejecuta sobre el lienzo activo (directa o con ventana de opciones).

Todos los metodos reciben un objeto PluginAPI (parametro `api`) que expone los
valores actuales del programa (colores, grosor, alpha, suavizado, seleccion, capa activa),
creacion de ventanas emergentes de opciones (`PluginOptionsWindow`) y operaciones seguras.
"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QSize, QPoint, QTimer
from PyQt6.QtGui import QColor, QImage, QPainterPath
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QSlider, QSpinBox,
    QCheckBox, QComboBox, QPushButton, QWidget, QFrame
)

from tools.base_tool import BaseTool


# Version de la API de plugins. Se incrementa solo ante cambios incompatibles.
PLUGIN_API_VERSION = 2


_ESTILO_SLIDER_PLUGIN = """
    QSlider::groove:horizontal {
        height: 8px;
        border-radius: 4px;
        background: rgba(128, 128, 128, 60);
    }
    QSlider::handle:horizontal {
        width: 14px;
        height: 18px;
        margin: -5px 0;
        background: #0078D7;
        border-radius: 4px;
    }
    QSlider::handle:horizontal:hover { background: #1a8fe8; }
"""

_ESTILO_RESET_INDIVIDUAL = """
    QPushButton {
        background: transparent;
        border: none;
        color: #88888C;
        font-size: 13px;
        padding: 0 2px;
    }
    QPushButton:hover { color: #0078D7; }
"""


class PluginOptionsWindow(QDialog):
    """
    Ventana emergente compacta de opciones para un plugin.

    Por defecto es no modal (`Qt.WindowType.Tool`), permitiendo que el usuario siga
    interactuando con el lienzo (clics, zoom, desplazamiento) mientras ajusta controles
    y observa la vista previa en tiempo real. Se cierra sola al desactivar el plugin.
    """

    def __init__(
        self,
        api: "PluginAPI",
        titulo: str = "",
        ancho: int = 340,
        modal: bool = False,
        on_change=None,
        on_apply=None,
        on_cancel=None,
        on_reset=None,
        on_undo=None,
        on_redo=None,
    ):
        parent = api._main_window
        super().__init__(parent)
        self._api = api
        self._info = api._info
        self._on_change = on_change
        self._on_apply = on_apply
        self._on_cancel = on_cancel
        self._on_reset = on_reset
        self._on_undo = on_undo
        self._on_redo = on_redo
        self._cerrando_silencioso = False
        self._pie_construido = False

        self._controles = {}     # clave -> (tipo, getter, setter, valor_defecto)
        self._bloqueando = False

        self.setWindowTitle(titulo or self._info.nombre_local())
        if modal:
            self.setModal(True)
        else:
            self.setWindowFlags(Qt.WindowType.Tool)
            self.setModal(False)
        self.setMinimumWidth(max(240, int(ancho)))
        self.setStyleSheet(
            "QDialog, QLabel, QCheckBox, QPushButton, QSpinBox, QComboBox { font-size: 11px; }"
        )

        self._layout_raiz = QVBoxLayout(self)
        self._layout_raiz.setContentsMargins(12, 10, 12, 10)
        self._layout_raiz.setSpacing(7)

        self._contenedor_controles = QWidget(self)
        self._layout_controles = QVBoxLayout(self._contenedor_controles)
        self._layout_controles.setContentsMargins(0, 0, 0, 0)
        self._layout_controles.setSpacing(6)
        self._layout_raiz.addWidget(self._contenedor_controles)

        # Temporizador corto para agrupar movimientos rapidos de sliders sin lag
        self._timer_cambio = QTimer(self)
        self._timer_cambio.setSingleShot(True)
        self._timer_cambio.setInterval(12)
        self._timer_cambio.timeout.connect(self._emitir_cambio)

    # ------------------------------------------------- construccion de controles
    def agregar_texto(self, texto: str) -> QLabel:
        lbl = QLabel(texto, self._contenedor_controles)
        lbl.setWordWrap(True)
        self._layout_controles.addWidget(lbl)
        return lbl

    def agregar_separador(self):
        linea = QFrame(self._contenedor_controles)
        linea.setFrameShape(QFrame.Shape.HLine)
        linea.setFrameShadow(QFrame.Shadow.Sunken)
        self._layout_controles.addWidget(linea)

    def agregar_slider(
        self,
        clave: str,
        etiqueta: str,
        minimo: int,
        maximo: int,
        valor_inicial: int,
        sufijo: str = "",
    ):
        from core.i18n import t
        bloque = QWidget(self._contenedor_controles)
        vbox = QVBoxLayout(bloque)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(2)

        fila_sup = QHBoxLayout()
        lbl = QLabel(etiqueta, bloque)
        fila_sup.addWidget(lbl)
        fila_sup.addStretch(1)

        spin = QSpinBox(bloque)
        spin.setRange(int(minimo), int(maximo))
        if sufijo:
            spin.setSuffix(sufijo)
        spin.setValue(int(valor_inicial))
        spin.setFixedWidth(68)

        btn_reset = QPushButton("↺", bloque)
        btn_reset.setFixedSize(20, 20)
        btn_reset.setToolTip(t("Restablecer"))
        btn_reset.setStyleSheet(_ESTILO_RESET_INDIVIDUAL)

        fila_sup.addWidget(spin)
        fila_sup.addWidget(btn_reset)
        vbox.addLayout(fila_sup)

        slider = QSlider(Qt.Orientation.Horizontal, bloque)
        slider.setRange(int(minimo), int(maximo))
        slider.setValue(int(valor_inicial))
        slider.setStyleSheet(_ESTILO_SLIDER_PLUGIN)
        vbox.addWidget(slider)

        def _sync_desde_slider(val):
            if spin.value() != val:
                spin.blockSignals(True)
                spin.setValue(val)
                spin.blockSignals(False)
            self._notificar_cambio_control()

        def _sync_desde_spin(val):
            if slider.value() != val:
                slider.blockSignals(True)
                slider.setValue(val)
                slider.blockSignals(False)
            self._notificar_cambio_control()

        slider.valueChanged.connect(_sync_desde_slider)
        spin.valueChanged.connect(_sync_desde_spin)
        btn_reset.clicked.connect(lambda: slider.setValue(int(valor_inicial)))

        self._layout_controles.addWidget(bloque)
        self._controles[clave] = (
            "slider",
            lambda: int(slider.value()),
            lambda v: slider.setValue(int(v)),
            int(valor_inicial),
        )
        return slider

    def agregar_checkbox(self, clave: str, etiqueta: str, valor_inicial: bool = False) -> QCheckBox:
        chk = QCheckBox(etiqueta, self._contenedor_controles)
        chk.setChecked(bool(valor_inicial))
        chk.toggled.connect(lambda _v: self._notificar_cambio_control())
        self._layout_controles.addWidget(chk)
        self._controles[clave] = (
            "checkbox",
            lambda: bool(chk.isChecked()),
            lambda v: chk.setChecked(bool(v)),
            bool(valor_inicial),
        )
        return chk

    def agregar_combo(self, clave: str, etiqueta: str, opciones: list, valor_inicial=None) -> QComboBox:
        fila = QWidget(self._contenedor_controles)
        hbox = QHBoxLayout(fila)
        hbox.setContentsMargins(0, 0, 0, 0)
        hbox.addWidget(QLabel(etiqueta, fila))
        combo = QComboBox(fila)
        pares = []
        for op in opciones:
            if isinstance(op, (tuple, list)) and len(op) >= 2:
                pares.append((op[0], str(op[1])))
            else:
                pares.append((op, str(op)))
        for val_id, texto in pares:
            combo.addItem(texto, val_id)
        if valor_inicial is not None:
            for idx, (val_id, _) in enumerate(pares):
                if val_id == valor_inicial:
                    combo.setCurrentIndex(idx)
                    break
        defecto = combo.currentData()
        combo.currentIndexChanged.connect(lambda _i: self._notificar_cambio_control())
        hbox.addWidget(combo, 1)
        self._layout_controles.addWidget(fila)

        def _set_combo(val):
            for idx in range(combo.count()):
                if combo.itemData(idx) == val:
                    combo.setCurrentIndex(idx)
                    break

        self._controles[clave] = (
            "combo",
            lambda: combo.currentData(),
            _set_combo,
            defecto,
        )
        return combo

    def agregar_boton_accion(self, etiqueta: str, callback) -> QPushButton:
        btn = QPushButton(etiqueta, self._contenedor_controles)
        btn.clicked.connect(lambda _c=False: self._llamar_seguro(callback))
        self._layout_controles.addWidget(btn)
        return btn

    def agregar_fila_botones(self, botones: list) -> list[QPushButton]:
        """Agrega una fila horizontal compacta de botones: [(etiqueta, callback[, ruta_icono]), ...]."""
        from PyQt6.QtGui import QIcon
        fila = QHBoxLayout()
        fila.setSpacing(6)
        creados = []
        for item in botones:
            etiqueta, callback = item[0], item[1]
            icono = item[2] if len(item) > 2 else None
            btn = QPushButton(etiqueta, self._contenedor_controles)
            if icono:
                btn.setIcon(QIcon(icono))
            btn.clicked.connect(lambda _c=False, cb=callback: self._llamar_seguro(cb))
            fila.addWidget(btn)
            creados.append(btn)
        self._layout_controles.addLayout(fila)
        return creados

    # --------------------------------------------------------- lectura y estado
    def valor(self, clave: str, defecto=None):
        entrada = self._controles.get(clave)
        return entrada[1]() if entrada is not None else defecto

    def valores(self) -> dict:
        return {k: entrada[1]() for k, entrada in self._controles.items()}

    def establecer_valor(self, clave: str, valor, emitir: bool = False):
        entrada = self._controles.get(clave)
        if entrada is None:
            return
        prev = self._bloqueando
        self._bloqueando = not emitir
        try:
            entrada[2](valor)
        finally:
            self._bloqueando = prev

    def restablecer_valores(self):
        self._bloqueando = True
        try:
            for _, (_, _, setter, val_def) in self._controles.items():
                setter(val_def)
        finally:
            self._bloqueando = False
        if self._on_reset is not None:
            self._llamar_seguro(self._on_reset)
        self._emitir_cambio()

    # ------------------------------------------------------ ciclo de vida / UI
    def _construir_pie(self):
        if self._pie_construido:
            return
        self._pie_construido = True
        from core.i18n import t

        self.agregar_separador()
        pie = QHBoxLayout()
        if self._controles or self._on_reset is not None:
            btn_reset = QPushButton(t("Restablecer"), self)
            btn_reset.clicked.connect(self.restablecer_valores)
            pie.addWidget(btn_reset)

        pie.addStretch(1)
        if self._on_apply is not None:
            btn_ok = QPushButton(t("Aplicar"), self)
            btn_ok.setDefault(True)
            btn_ok.clicked.connect(self._confirmar)
            btn_cancel = QPushButton(t("Cancelar"), self)
            btn_cancel.clicked.connect(self._cancelar)
            pie.addWidget(btn_ok)
            pie.addWidget(btn_cancel)
        else:
            btn_cerrar = QPushButton(t("Cerrar"), self)
            btn_cerrar.clicked.connect(self._cancelar)
            pie.addWidget(btn_cerrar)
        self._layout_raiz.addLayout(pie)

    def _posicionar_esquina_lienzo(self):
        mw = self._api._main_window
        if mw is None:
            return
        self.adjustSize()
        geo = mw.frameGeometry()
        x = max(geo.left() + 20, geo.right() - self.width() - 36)
        y = geo.top() + 92
        self.move(x, y)

    def mostrar(self):
        """Muestra la ventana de opciones (modal con exec() o flotante con show())."""
        self._construir_pie()
        self._posicionar_esquina_lienzo()
        if self.isModal():
            return self.exec()
        self.show()
        self.raise_()
        return None

    def cerrar(self):
        """Cierra la ventana sin disparar el callback de cancelacion."""
        if self._timer_cambio.isActive():
            self._timer_cambio.stop()
        self._cerrando_silencioso = True
        try:
            self.close()
        finally:
            self._cerrando_silencioso = False

    # ------------------------------------------------------- despacho seguro
    def _llamar_seguro(self, fn, *args):
        if fn is None:
            return None
        from core.plugin_manager import PluginManager
        return PluginManager.instancia().llamar_seguro(self._info, fn, *args)

    def _notificar_cambio_control(self):
        if self._bloqueando:
            return
        if not self._timer_cambio.isActive():
            self._timer_cambio.start()

    def _emitir_cambio(self):
        if self._on_change is not None:
            self._llamar_seguro(self._on_change, self.valores())

    def _confirmar(self):
        if self._timer_cambio.isActive():
            self._timer_cambio.stop()
            self._emitir_cambio()
        self._cerrando_silencioso = True
        if self._on_apply is not None:
            self._llamar_seguro(self._on_apply, self.valores())
        if self.isModal():
            super().accept()
        else:
            self.close()

    def _cancelar(self):
        if self._timer_cambio.isActive():
            self._timer_cambio.stop()
        self._cerrando_silencioso = True
        if self._on_cancel is not None:
            self._llamar_seguro(self._on_cancel)
        elif not self.isModal():
            self._api.desactivar()
        if self.isModal():
            super().reject()
        else:
            self.close()

    def keyPressEvent(self, event):
        mods = event.modifiers()
        es_ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
        es_shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
        if es_ctrl and event.key() == Qt.Key.Key_Z:
            if es_shift and self._on_redo is not None:
                self._llamar_seguro(self._on_redo)
                event.accept()
                return
            if not es_shift and self._on_undo is not None:
                self._llamar_seguro(self._on_undo)
                event.accept()
                return
        if es_ctrl and event.key() == Qt.Key.Key_Y and self._on_redo is not None:
            self._llamar_seguro(self._on_redo)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._on_apply is not None:
            for w in self.findChildren(QSpinBox):
                w.interpretText()
            self._confirmar()
            event.accept()
            return
        if event.key() == Qt.Key.Key_Escape:
            self._cancelar()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        if not self._cerrando_silencioso:
            self._cerrando_silencioso = True
            if self._on_cancel is not None:
                self._llamar_seguro(self._on_cancel)
            elif not self.isModal():
                self._api.desactivar()
        super().closeEvent(event)


class PluginTool:
    """Clase base para herramientas de plugin. Sobrescribir solo los metodos necesarios."""

    def on_activate(self, api: "PluginAPI"):
        pass

    def on_deactivate(self, api: "PluginAPI"):
        pass

    def mouse_press(self, api: "PluginAPI", event):
        pass

    def mouse_move(self, api: "PluginAPI", event):
        pass

    def mouse_release(self, api: "PluginAPI", event):
        pass

    def draw_preview(self, api: "PluginAPI", painter):
        """Dibuja superposiciones en coordenadas de documento encima de la capa."""
        pass

    def preview_layer(self, api: "PluginAPI") -> QImage | None:
        """Opcional: devuelve una QImage que reemplaza visualmente la capa activa en vivo."""
        return None

    def key_press(self, api: "PluginAPI", event) -> bool:
        """Devuelve True si la tecla fue consumida por el plugin."""
        return False


class PluginAction:
    """Clase base para acciones de plugin (se ejecutan una vez)."""

    def ejecutar(self, api: "PluginAPI"):
        pass


class PluginAPI:
    """Puente entre el plugin y el programa. Todas las propiedades se leen en vivo."""

    def __init__(self, canvas, main_window, info, adapter=None):
        self._canvas = canvas
        self._main_window = main_window
        self._info = info
        self._adapter = adapter
        self.color_activo = QColor(canvas.color_primario) if canvas is not None else QColor(0, 0, 0)

    # ------------------------------------------------------------------ valores
    @property
    def plugin_id(self) -> str:
        return self._info.id

    @property
    def color_primario(self) -> QColor:
        return QColor(self._canvas.color_primario)

    @property
    def color_secundario(self) -> QColor:
        return QColor(self._canvas.color_secundario)

    @property
    def grosor(self) -> int:
        return max(1, int(getattr(self._canvas, 'grosor_pincel', 3)))

    @property
    def alpha(self) -> int:
        """Transparencia (0-255) del color primario, definida en el panel de color."""
        return int(self._canvas.color_primario.alpha())

    @property
    def suavizado(self) -> bool:
        return bool(getattr(self._canvas, 'suavizado_pincel', True))

    @property
    def idioma(self) -> str:
        from core.i18n import I18nManager
        return getattr(I18nManager(), 'codigo_idioma', 'es') or 'es'

    @property
    def escala(self) -> float:
        """Factor de zoom actual (1.0 = 100%). Util para tamanos constantes en pantalla."""
        sf = getattr(self._canvas, 'scale_factor', 1.0)
        return sf if sf > 0 else 1.0

    def texto(self, traducciones: dict, defecto: str = "") -> str:
        """Devuelve el texto en el idioma activo a partir de un dict {codigo: texto}."""
        from core.plugin_manager import elegir_traduccion
        return elegir_traduccion(traducciones, self.idioma) or defecto

    # -------------------------------------------------------------- documento
    def tamano_documento(self) -> QSize:
        return QSize(self._canvas.layer_mgr.width, self._canvas.layer_mgr.height)

    def capa_activa(self) -> QImage:
        """Imagen de la capa activa (solo lectura). Para modificarla usar modificar_capa()."""
        return self._canvas.layer_mgr.buffer

    def modificar_capa(self) -> QImage:
        """Prepara la capa activa para escritura y la devuelve. Llamar luego a confirmar_cambios()."""
        lm = self._canvas.layer_mgr
        if hasattr(lm, 'preparar_para_modificacion'):
            lm.preparar_para_modificacion()
        return lm.buffer

    def confirmar_cambios(self, nombre_historial: str):
        """Registra la modificacion en el historial (deshacer/rehacer) y refresca el lienzo."""
        c = self._canvas
        if hasattr(c.layer_mgr, 'invalidate_cache'):
            c.layer_mgr.invalidate_cache()
        c.push_document_state(nombre_historial)
        if getattr(c, 'callback_modificado', None):
            c.callback_modificado()
        c.update()

    # -------------------------------------------------------------- seleccion
    def hay_seleccion(self) -> bool:
        eng = self._canvas.selection_engine
        return bool(eng.has_selection() and not eng.active_path.isEmpty())

    def seleccion_path(self) -> QPainterPath | None:
        if not self.hay_seleccion():
            return None
        return QPainterPath(self._canvas.selection_engine.active_path)

    def seleccion_set_path(self, path: QPainterPath, nombre_historial: str | None = None):
        self._canvas.selection_engine.set_path(QPainterPath(path))
        if nombre_historial:
            self._canvas.push_document_state(nombre_historial, force=True)
        self._canvas.update()

    def seleccion_limpiar(self):
        self._canvas.selection_engine.clear_selection()
        self._canvas.update()

    def hay_recorte_flotante(self) -> bool:
        eng = self._canvas.selection_engine
        return bool(eng.floating_image is not None and not eng.floating_image.isNull())

    def recorte_flotante(self) -> tuple[QPoint, QImage] | None:
        if not self.hay_recorte_flotante():
            return None
        eng = self._canvas.selection_engine
        return QPoint(eng.original_image_pos), QImage(eng.floating_image)

    def confirmar_recorte_flotante(self):
        if self.hay_recorte_flotante():
            from tools.move_select_pixels import MoveSelectPixelsTool
            MoveSelectPixelsTool.commit_floating_image(self._canvas)

    # ----------------------------------------------------------------- interfaz
    def crear_ventana_opciones(
        self,
        titulo: str = "",
        ancho: int = 340,
        modal: bool = False,
        on_change=None,
        on_apply=None,
        on_cancel=None,
        on_reset=None,
        on_undo=None,
        on_redo=None,
    ) -> PluginOptionsWindow:
        """Crea una ventana emergente de parametros vinculada al ciclo de vida del plugin."""
        ventana = PluginOptionsWindow(
            self,
            titulo=titulo,
            ancho=ancho,
            modal=modal,
            on_change=on_change,
            on_apply=on_apply,
            on_cancel=on_cancel,
            on_reset=on_reset,
            on_undo=on_undo,
            on_redo=on_redo,
        )
        if self._adapter is not None:
            self._adapter.registrar_ventana(ventana)
        return ventana

    def refrescar(self):
        self._canvas.update()

    def activar_herramienta_mover(self):
        mw = self._main_window
        if mw is not None and hasattr(mw, 'activar_herramienta_mover'):
            mw.activar_herramienta_mover()

    def desactivar(self):
        """Sale de la herramienta del plugin y vuelve a la ultima herramienta del programa."""
        from core.plugin_manager import PluginManager
        PluginManager.instancia().volver_a_herramienta_programa()

    def mostrar_aviso(self, texto: str):
        from PyQt6.QtWidgets import QMessageBox
        QMessageBox.information(self._main_window, self._info.nombre_local(), texto)


class PluginToolAdapter(BaseTool):
    """Adapta un PluginTool a la interfaz interna BaseTool, aislando errores del plugin."""

    # El lienzo no confirma ni limpia la seleccion al activar esta herramienta
    preserva_seleccion = True

    def __init__(self, info, instancia_plugin, manager):
        super().__init__(info.nombre_local(), info.ruta_icono or "")
        self.info = info
        self.plugin = instancia_plugin
        self.manager = manager
        self.plugin_usa = tuple(info.usa)
        self.plugin_id = info.id
        self._ventanas: list[PluginOptionsWindow] = []

    def registrar_ventana(self, ventana: PluginOptionsWindow):
        self._ventanas = [v for v in self._ventanas if v is not None]
        self._ventanas.append(ventana)

    def cerrar_ventanas(self):
        ventanas, self._ventanas = self._ventanas, []
        for v in ventanas:
            try:
                if v is not None:
                    v.cerrar()
            except Exception:
                pass

    def _api(self, canvas, color_activo=None) -> PluginAPI:
        api = PluginAPI(canvas, getattr(canvas, 'main_window', None), self.info, adapter=self)
        if color_activo is not None:
            api.color_activo = QColor(color_activo)
        return api

    def _call(self, metodo, canvas, *args, color_activo=None, defecto=None):
        fn = getattr(self.plugin, metodo, None)
        if fn is None:
            return defecto
        return self.manager.llamar_seguro(self.info, fn, self._api(canvas, color_activo), *args, defecto=defecto)

    def on_activate(self, canvas):
        self.cerrar_ventanas()
        self._call('on_activate', canvas)

    def on_deactivate(self, canvas):
        self.cerrar_ventanas()
        self._call('on_deactivate', canvas)

    def mouse_press(self, canvas, event, color_activo=None):
        self._call('mouse_press', canvas, event, color_activo=color_activo)

    def mouse_move(self, canvas, event, color_activo=None):
        self._call('mouse_move', canvas, event, color_activo=color_activo)

    def mouse_release(self, canvas, event, color_activo=None):
        self._call('mouse_release', canvas, event, color_activo=color_activo)

    def draw_preview(self, painter, canvas):
        if type(self.plugin).draw_preview is PluginTool.draw_preview:
            return
        painter.save()
        try:
            self._call('draw_preview', canvas, painter)
        finally:
            painter.restore()

    def preview_layer(self, canvas) -> QImage | None:
        if type(self.plugin).preview_layer is PluginTool.preview_layer:
            return None
        return self._call('preview_layer', canvas, defecto=None)

    def key_press(self, canvas, event, color_activo=None):
        return bool(self._call('key_press', canvas, event, color_activo=color_activo, defecto=False))
