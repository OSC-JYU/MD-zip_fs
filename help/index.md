# Zip

Unpacks **ZIP files**. When you upload a ZIP (or run **Unzip** on one), every file in it becomes a
file of the desk, collected in a new set named "Files from zip". PDFs among them are split into
pages, just like PDFs you upload directly.

## Unzip

* **Only these file types** (optional): unpack only some kinds of files, e.g. `pdf, jpg` to skip
  everything else. Empty unpacks every file.
* Folders inside the ZIP are not kept: all files land in the same set, under their own names.
  Two files with the same name in different folders both appear, with the same name.
* Hidden files and the extra files macOS adds to ZIPs (`__MACOSX`, `._name`), as well as
  `Thumbs.db` and `desktop.ini`, are left out.
* File names with Finnish and Swedish letters (ä, ö, å) from ZIPs made on Windows come out right.

### Limits

To protect the server from broken or malicious ZIPs, a ZIP is refused when it has more than
20 000 files, unpacks to more than 20 GB, or contains a large file that is compressed suspiciously
well (a "ZIP bomb"). Split very large collections into several ZIPs.

## Downloading a set

The **Download set** button packs the files into one ZIP. Its `README.md` describes the processing
history supplied by MessyDesk and gives the number of files packed. The Zip service must be running.
