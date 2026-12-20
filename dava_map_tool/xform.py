import numpy as np
def quat_to_mat(q):
    x,y,z,w = q; n = x*x+y*y+z*z+w*w; s = 2.0/n
    return np.array([[1-s*(y*y+z*z), s*(x*y-z*w),   s*(x*z+y*w)],
                     [s*(x*y+z*w),   1-s*(x*x+z*z), s*(y*z-x*w)],
                     [s*(x*z-y*w),   s*(y*z+x*w),   1-s*(x*x+y*y)]])
def trs(t, r, s):
    M = np.eye(4); M[:3,:3] = quat_to_mat(r) @ np.diag(s); M[:3,3] = t; return M   # column-vector: p' = M p
def tc(n):
    for k,c in n['components'].items():
        if k!='count' and c.get('comp.typename')=='TransformComponent': return c
