from .store import connect, register, observe


def seed(db, board="demo:example"):
    register(db, "example.invalid", "Example", "Services",
             "https://example.invalid/jobs", "NYC", board)


A = ("10", "Account manager", "https://example.invalid/10")
B = ("11", "Operations coordinator", "https://example.invalid/11")

if __name__ == "__main__":
    db = connect(":memory:")
    seed(db)
    for i, (rows, ok) in enumerate([([A, B], True), ([B], False), ([B], True),
                                    ([B], True), ([A, B], True)], 1):
        result = observe(db, "demo:example", str(i), rows, complete=ok)
        print(i, result, *db.execute("SELECT title,state FROM jobs WHERE external_id='10'").fetchone())
    db.close()
