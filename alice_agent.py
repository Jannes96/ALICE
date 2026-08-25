from main import AliceApp


def main():
    app = AliceApp()
    app.protocol("WM_DELETE_WINDOW", app.withdraw)
    app.iconify()
    app.mainloop()


if __name__ == "__main__":
    main()
