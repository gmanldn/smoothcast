"""The package's own ``yt-dlp`` program, which the isolated link worker starts (#10696)."""
import os
import sys

if __name__ == "__main__":
    os.environ["YTDLP_NO_PLUGINS"] = "1"  # only the code inside the package
    if sys.platform == "darwin":
        import ytdlp_macos
        ytdlp_macos.install_if_confined()  # before yt-dlp takes the names it replaces
    import yt_dlp

    yt_dlp.main(sys.argv[1:])  # given its arguments like this, it reads no configuration file (#10703)
