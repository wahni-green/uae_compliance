"""Keeping credentials out of error logs. Frappe logs the local variables of every frame of a failed
call, and masks only those with a sensitive name; a token inside a dict called `kwargs` or `headers`
is written in the clear. A value that masks itself when printed is safe wherever it is held."""

MASK = "********"


class SecretHeaders(dict):
	"""Request headers that print their names but never their values. It is a plain dict to
	`requests`, which sends the real values."""

	def __repr__(self) -> str:
		return "{" + ", ".join(f"{name!r}: {MASK!r}" for name in self) + "}"

	__str__ = __repr__
