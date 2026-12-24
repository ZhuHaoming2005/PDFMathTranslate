if __name__ == "__main__":
    from multiprocessing import freeze_support

    freeze_support()
    from pdftrans.cli.main import main

    main()
