"""Small least-squares helpers (standard library only).

polyfit fits y = c0 + c1 x + ... + cd x^d. x is centred and scaled to [-1, 1] before the
fit and the columns are orthogonalised with modified Gram-Schmidt (a thin QR), so raw ADC
counts in the millions do not make the problem ill-conditioned. Coefficients are returned
for the raw x, with their standard errors.
"""
import math
from math import comb


class FitError(ValueError):
    pass


def _qr(columns):
    """Thin QR of a matrix given as a list of columns (modified Gram-Schmidt). Returns (Q cols, R rows)."""
    p = len(columns)
    q = [list(c) for c in columns]
    r = [[0.0] * p for _ in range(p)]
    for j in range(p):
        for i in range(j):
            d = sum(a * b for a, b in zip(q[i], q[j]))
            r[i][j] = d
            q[j] = [b - d * a for a, b in zip(q[i], q[j])]
        norm = math.sqrt(sum(v * v for v in q[j]))
        if norm == 0.0 or norm < 1e-12 * max(1.0, math.sqrt(sum(v * v for v in columns[j]))):
            raise FitError('design matrix is rank deficient (too few distinct points for the model)')
        r[j][j] = norm
        q[j] = [v / norm for v in q[j]]
    return q, r


def _back_substitute(r, b):
    p = len(b)
    x = [0.0] * p
    for i in range(p - 1, -1, -1):
        x[i] = (b[i] - sum(r[i][k] * x[k] for k in range(i + 1, p))) / r[i][i]
    return x


def _upper_inverse(r):
    p = len(r)
    inv = [[0.0] * p for _ in range(p)]
    for j in range(p):
        e = [1.0 if i == j else 0.0 for i in range(p)]
        col = _back_substitute(r, e)
        for i in range(p):
            inv[i][j] = col[i]
    return inv


def lstsq(columns, y):
    """Solve min |A a - y| for A given as columns. Returns (a, (A^T A)^-1)."""
    q, r = _qr(columns)
    a = _back_substitute(r, [sum(qi * yi for qi, yi in zip(qc, y)) for qc in q])
    rinv = _upper_inverse(r)
    p = len(a)
    cov = [[sum(rinv[i][k] * rinv[j][k] for k in range(p)) for j in range(p)] for i in range(p)]
    return a, cov


def polyval(coefficients, x):
    """Evaluate c0 + c1 x + c2 x^2 ... (Horner)."""
    v = 0.0
    for c in reversed(coefficients):
        v = v * x + c
    return v


def polyfit(x, y, degree):
    """Least-squares polynomial fit. Returns a dict with coefficients (raw x), their standard errors,
    residuals, rms and max residual, residual standard error and degrees of freedom."""
    n = len(x)
    if n != len(y):
        raise FitError('x and y differ in length')
    if degree < 1:
        raise FitError('degree must be at least 1')
    p = degree + 1
    if n < p:
        raise FitError(f'{n} point(s) cannot determine a degree-{degree} polynomial ({p} coefficients)')
    lo, hi = min(x), max(x)
    centre = (lo + hi) / 2.0
    scale = (hi - lo) / 2.0
    if scale <= 0:
        raise FitError('all x values are equal')
    u = [(v - centre) / scale for v in x]
    cols = [[ui ** k for ui in u] for k in range(p)]
    a, cov_a = lstsq(cols, y)
    # Map scaled coefficients a_k (in u = (x - m) / s) to raw coefficients c_j: c = T a
    t = [[0.0] * p for _ in range(p)]
    for k in range(p):
        for j in range(k + 1):
            t[j][k] = comb(k, j) * (-centre) ** (k - j) / scale ** k
    c = [sum(t[j][k] * a[k] for k in range(p)) for j in range(p)]
    residuals = [polyval(c, xi) - yi for xi, yi in zip(x, y)]
    dof = n - p
    sse = sum(r * r for r in residuals)
    sigma = math.sqrt(sse / dof) if dof > 0 else None
    stderr = None
    if sigma is not None:
        cov_c = [[sum(t[i][k] * cov_a[k][l] * t[j][l] for k in range(p) for l in range(p)) for j in range(p)]
                 for i in range(p)]
        stderr = [sigma * math.sqrt(max(cov_c[i][i], 0.0)) for i in range(p)]
    return {'degree': degree, 'coefficients': c, 'coefficient_stderr': stderr, 'residuals': residuals,
            'n': n, 'dof': dof, 'rms_residual': math.sqrt(sse / n), 'max_abs_residual': max(abs(r) for r in residuals),
            'residual_std_error': sigma, 'x_range': [lo, hi]}


def mean_std(values):
    """Mean and sample standard deviation (std None for fewer than two values)."""
    n = len(values)
    if not n:
        return None, None
    m = math.fsum(values) / n
    if n < 2:
        return m, None
    return m, math.sqrt(math.fsum((v - m) ** 2 for v in values) / (n - 1))
