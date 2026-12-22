"""
main.py
--------
Punto de entrada de SQL Automation Suite.

Ejecutar:
    python main.py
"""
import sys
from PySide6.QtWidgets import QApplication, QMessageBox

from ui.main_window import MainWindow
from ui.theme import apply_theme


def main():
    app = QApplication(sys.argv)
    apply_theme(app, "light")
    app.setApplicationName("SQL Automation Suite")

    try:
        window = MainWindow()
    except Exception as exc:
        QMessageBox.critical(
            None,
            "Error al iniciar",
            f"No fue posible iniciar la aplicación con SQL Server:\n{exc}",
        )
        return
    window.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
