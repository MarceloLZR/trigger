"""
main.py
--------
Punto de entrada de SQL Automation Suite.

Ejecutar:
    python main.py
"""
import sys
from PySide6.QtWidgets import QApplication

from ui.main_window import MainWindow
from ui.theme import apply_theme


def main():
    app = QApplication(sys.argv)
    apply_theme(app, "light")
    app.setApplicationName("SQL Automation Suite")

    window = MainWindow()
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
