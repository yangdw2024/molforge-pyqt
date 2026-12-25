from setuptools import setup, find_packages

setup(
    name="molforge-pyqt",
    version="0.8.0",
    packages=find_packages(include=["molforge", "molforge.*"]),
    py_modules=["main"],
    include_package_data=True,
)
