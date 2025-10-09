from PyQt5.QtCore import pyqtSignal, Qt, QPoint
from PyQt5.QtWidgets import (
    QLabel, QDialog, QVBoxLayout, QPushButton, QHBoxLayout,
    QColorDialog, QSlider, QRadioButton
)
from PyQt5.QtGui import QPixmap, QPainter, QPen, QColor

class MaskDrawingLabel(QLabel):
    def __init__(self, image, polygons=None, parent=None):
        super().__init__(parent)
        self.setPixmap(image)
        self.image = image
        self.setFixedSize(image.size())
        self.polygons = [poly.copy() for poly in polygons] if polygons else []
        self.current_polygon = []
        self.setMouseTracking(True)
        self.setCursor(Qt.CrossCursor)
        self.redraw()

    def redraw(self):
        disp = QPixmap(self.image)
        painter = QPainter(disp)
        poly_pen = QPen(QColor(0,255,255,160), 2)
        fill_poly = QColor(0,0,0,80)
        pt_pen = QPen(QColor(255,0,0), 7)
        for poly in self.polygons:
            if len(poly) >= 3:
                points = [QPoint(x, y) for x, y in poly]
                painter.setPen(poly_pen)
                painter.setBrush(fill_poly)
                painter.drawPolygon(*points)
                for x, y in poly:
                    painter.setPen(pt_pen)
                    painter.drawPoint(x, y)
        if self.current_polygon:
            painter.setPen(QPen(QColor(0,255,0), 2))
            for i in range(1, len(self.current_polygon)):
                painter.drawLine(QPoint(*self.current_polygon[i-1]), QPoint(*self.current_polygon[i]))
            for x, y in self.current_polygon:
                painter.setPen(QPen(QColor(0, 255, 0), 7))
                painter.drawPoint(x, y)
        painter.end()
        self.setPixmap(disp)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.current_polygon.append((event.x(), event.y()))
            self.redraw()
        elif event.button() == Qt.RightButton:
            if self.current_polygon:
                self.current_polygon.pop()
            elif self.polygons:
                self.polygons.pop()
            self.redraw()

    def mouseDoubleClickEvent(self, event):
        if len(self.current_polygon) > 2:
            self.polygons.append(self.current_polygon.copy())
            self.current_polygon = []
            self.redraw()

    def clear_all(self):
        self.current_polygon = []
        self.polygons = []
        self.redraw()

    def get_polygons(self):
        return [p.copy() for p in self.polygons]

class MaskEditorWidget(QDialog):
    apply_mask = pyqtSignal()

    def __init__(self, camera_id, qimage, pre_polygons=None, prev_style=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Edit Mask Area for Camera {camera_id}")

        # === Modern, cohesive style sheet ===
        self.setStyleSheet("""
            QDialog {
                background-color: #131212;
                border-radius: 16px;
                color: #FFFBFA;
            }
            QLabel {
                color: #FFFBFA;
                font-size: 15px;
                font-weight: 600;
                background-color: transparent;
            }
            QRadioButton {
                color: #FFFBFA;
                font-size: 14px;
                font-weight: 600;
            }
            QPushButton {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(255, 150, 100, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                font-weight: bold;
                color: #FFFBFA;
                border: 1px solid #FFFBFA;
                border-radius: 8px;
                min-width: 96px;
                padding: 8px 0;
                font-size: 15px;
            }
            QPushButton:hover {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:0,
                    stop:0 rgba(255, 170, 120, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
                color: #FFFBFA;
            }
            QPushButton:pressed {
                background: qlineargradient(
                    x1:0, y1:0, x2:1, y2:1,
                    stop:0 rgba(200, 70, 30, 255),
                    stop:1 rgba(244, 87, 35, 255)
                );
            }
            QSlider {
                min-width: 100px;
                max-width: 180px;
            }
            QSlider::groove:horizontal {
                border: 1px solid #fa712f;
                height: 10px;
                background: #513321;
                margin: 0px;
                border-radius: 5px;
            }
            QSlider::handle:horizontal {
                background: #f46e21;
                border: 2px solid #ffb384;
                width: 20px;
                height: 20px;
                margin: -6px 0px;
                border-radius: 10px;
            }
            QSlider::handle:horizontal:hover {
                background: #fa712f;
                border: 2px solid #fff;
            }
            QSlider::sub-page:horizontal {
                background: #f46e21;
                border-radius: 5px;
            }
            QSlider::add-page:horizontal {
                background: #392012;
                border-radius: 5px;
            }
        """)
        # === End style sheet ===

        pixmap = QPixmap.fromImage(qimage)
        self.label = MaskDrawingLabel(pixmap, pre_polygons)

        # --- Centered Heading ---
        heading = QLabel(f"Mask Area for Camera {camera_id}")
        heading.setAlignment(Qt.AlignCenter)
        heading.setStyleSheet("font-weight: bold; font-size: 22px; color: #FFFBFA; margin-bottom: 8px;")

        # --- Centered Guide Label ---
        guide = QLabel("Left-click: add point | Double left-click: close shape | Right-click: undo/clear")
        guide.setStyleSheet("color: #FFFBFA; font-size: 12px; font-weight: bold; padding-bottom:8px;")
        guide.setAlignment(Qt.AlignCenter)

        # --- Mask mode section ---
        self.mode_blur = QRadioButton("Blur")
        self.mode_color = QRadioButton("Color")
        self.mode_blur.setChecked(True if not prev_style or prev_style[0] == "blur" else False)
        self.mode_color.setChecked(True if prev_style and prev_style[0] == "color" else False)

        self.blur_slider = QSlider(Qt.Horizontal)
        self.blur_slider.setMinimum(3)
        self.blur_slider.setMaximum(99)
        self.blur_slider.setSingleStep(2)
        self.blur_slider.setValue(prev_style[1] if prev_style and prev_style[0] == "blur" else 31)
        self.blur_slider.setToolTip("Blur strength (odd, higher=more blur)")

        self.color_picker = QPushButton("Color")
        self.current_color = QColor(0, 0, 0)
        if prev_style and prev_style[0] == "color":
            r, g, b, _ = prev_style[1]
            self.current_color = QColor(r, g, b)
        self.color_picker.setEnabled(self.mode_color.isChecked())
        self.color_picker.clicked.connect(self.pick_color)

        self.alpha_slider = QSlider(Qt.Horizontal)
        self.alpha_slider.setMinimum(0)
        self.alpha_slider.setMaximum(255)
        self.alpha_slider.setSingleStep(1)
        self.alpha_slider.setValue(prev_style[1][3] if prev_style and prev_style[0] == "color" else 150)
        self.alpha_slider.setToolTip("Transparency")
        self.alpha_slider.setEnabled(self.mode_color.isChecked())
        # Removed alpha_label to remove number display

        def update_mode():
            self.blur_slider.setEnabled(self.mode_blur.isChecked())
            self.color_picker.setEnabled(self.mode_color.isChecked())
            self.alpha_slider.setEnabled(self.mode_color.isChecked())
        self.mode_blur.toggled.connect(update_mode)
        self.mode_color.toggled.connect(update_mode)

        # Removed alpha label text updates since label is removed

        # --- Buttons ---
        self.apply_button = QPushButton("Apply")
        self.apply_button.clicked.connect(self.accept)
        self.apply_button.setFixedSize(120, 38)
        self.clear_button = QPushButton("Clear All")
        self.clear_button.setFixedSize(120, 38)
        self.clear_button.clicked.connect(self.label.clear_all)

        # --- Blur/Color Options, Properly Aligned ---
        mode_layout = QHBoxLayout()
        mode_layout.setSpacing(28)

        blur_group = QHBoxLayout()
        blur_group.setSpacing(8)
        blur_group.addWidget(self.mode_blur)
        blur_label = QLabel("Blur")
        blur_label.setMinimumWidth(80)
        blur_label.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        blur_group.addWidget(blur_label)
        blur_group.addWidget(self.blur_slider)
        mode_layout.addLayout(blur_group)

        mode_layout.addSpacing(20)

        color_group = QHBoxLayout()
        color_group.setSpacing(8)
        color_group.addWidget(self.mode_color)
        color_group.addWidget(self.color_picker)
        alpha_label = QLabel("Opacity")
        alpha_label.setMinimumWidth(80)
        alpha_label.setAlignment(Qt.AlignVCenter | Qt.AlignRight)
        color_group.addWidget(alpha_label)
        color_group.addWidget(self.alpha_slider)
        # Removed: color_group.addWidget(self.alpha_label)
        mode_layout.addLayout(color_group)

        mode_layout.setAlignment(Qt.AlignCenter)

        # --- Center the buttons ---
        btns = QHBoxLayout()
        btns.setSpacing(30)
        btns.addStretch()
        btns.addWidget(self.apply_button)
        btns.addWidget(self.clear_button)
        btns.addStretch()
        btns.setAlignment(Qt.AlignCenter)

        # --- Main Layout ---
        layout = QVBoxLayout()
        layout.setSpacing(22)
        layout.addWidget(heading)
        layout.addWidget(guide)
        layout.addWidget(self.label, alignment=Qt.AlignCenter)
        layout.addSpacing(10)
        layout.addLayout(mode_layout)
        layout.addSpacing(18)
        layout.addLayout(btns)
        layout.addStretch()
        self.setLayout(layout)

        # --- Make dialog box larger, comfortable ---
        self.setMinimumWidth(pixmap.width() + 180)
        self.setMinimumHeight(pixmap.height() + 250)
        self.resize(pixmap.width() + 180, pixmap.height() + 250)

    def get_polygons(self):
        return self.label.get_polygons()

    def pick_color(self):
        color_dialog = QColorDialog(self.current_color, self)
        color_dialog.setOption(QColorDialog.DontUseNativeDialog, True)
        color_dialog.setStyleSheet("""
        QColorDialog {
            background-color: #131212;
            color: #FFFBFA;
        }
        QLabel, QAbstractButton {
            color: #FFFBFA;
            font-weight: 600;
            font-size: 15px;
        }
        QPushButton {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 150, 100, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
            color: #FFFBFA;
            border: 1px solid #FFFBFA;
            border-radius: 7px;
            min-width: 78px;
            padding: 6px 0;
            font-size: 14px;
        }
        QPushButton:hover {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:0,
                stop:0 #ffa06b,
                stop:1 #fa712f
            );
            color: #FFF3E3;
        }
        QPushButton:pressed {
            background: qlineargradient(
                x1:0, y1:0, x2:1, y2:1,
                stop:0 rgba(255, 170, 120, 255),
                stop:1 rgba(244, 87, 35, 255)
            );
        }
        QFrame, QToolButton {
            border-radius: 7px;
            background-color: #2C1D1D;
        }
    """)
        color = color_dialog.getColor()
        if color.isValid():
            self.current_color = color

    def get_mask_style(self):
        if self.mode_blur.isChecked():
            blur = self.blur_slider.value()
            blur = blur if blur % 2 == 1 else blur + 1
            return ("blur", blur)
        else:
            c = self.current_color
            alpha = self.alpha_slider.value()
            return ("color", (c.red(), c.green(), c.blue(), alpha))

    def apply_and_close(self):
        self.accept()
