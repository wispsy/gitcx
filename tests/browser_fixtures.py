"""Small native snapshots shared by service and HTTP browser qualification."""

from gitdx import Blob, Commit, Tree, TreeEntry


def snapshots(repo):
    files = {name: repo.objects.write(Blob(data).to_raw()) for name, data in (
        (b"hello.txt", b"hello\n"), (b"<img src=x onerror=alert(1)>.html", b"<script>alert('blob')</script>\n"),
        (b"binary.dat", b"\0\xffbinary"), (b"link", b"../../outside"), (b"odd-\xff.txt", b"byte name\n"))}
    entries = tuple(TreeEntry(0o120000 if name == b"link" else 0o100644, name, oid) for name, oid in files.items())
    directory = repo.objects.write(Tree((TreeEntry(0o100644, b"nested.txt", files[b"hello.txt"]),), repo.object_format).to_raw())
    tree = repo.objects.write(Tree(entries + (TreeEntry(0o40000, b"dir", directory),), repo.object_format).to_raw())
    identity = b"Example <example@example.test> 1 +0000"
    before = repo.objects.write(Commit.create(tree, author=identity, committer=identity,
        message=b"<script>alert('commit')</script>\n").to_raw())
    changed = repo.objects.write(Blob(b"hello\nsecond line\n").to_raw())
    next_tree = repo.objects.write(Tree(tuple(e for e in entries if e.name != b"hello.txt") +
        (TreeEntry(0o100644, b"hello.txt", changed), TreeEntry(0o40000, b"dir", directory)), repo.object_format).to_raw())
    after = repo.objects.write(Commit.create(next_tree, author=identity, committer=identity,
        message=b"Feature change\n", parents=(before,)).to_raw())
    repo.refs.update("refs/heads/main", before, expected=None)
    repo.refs.update("refs/heads/feature", after, expected=None)
    return before, after
