bl_info = {
    "name": "Gradient Studio",
    "author": "Gradient Studio",
    "version": (0, 1, 0),
    "blender": (5, 2, 0),
    "location": "3D Viewport > Sidebar (N) > Gradient Studio",
    "description": "Animated chroma gradients with fluted glass, looped dynamics and render presets",
    "category": "Render",
}

import bpy
import math
import platform
import random
from bpy.props import (BoolProperty, EnumProperty, FloatProperty,
                       FloatVectorProperty, IntProperty, PointerProperty)
from bpy.app.handlers import persistent
from mathutils import Vector

FRAME_LONG = 3.5556      # world units covered by the long side of the frame
SLAB = 5.4               # glass slab size (covers the frame at any angle)
TAU = 6.283185307179586

COLL = "GradientStudio"
OBJ_GRAD = "GS_Gradient"
OBJ_GLASS = "GS_Glass"
OBJ_CAM = "GS_Camera"
OBJ_RIG = "GS_LightRig"
OBJ_KEY = "GS_Key"
OBJ_RIM = "GS_Rim"
MAT_GRAD = "GS_GradientMat"
MAT_GLASS = "GS_GlassMat"
NG_TIME = "GS_Time"
NG_GLASS = "GS_GlassGeo"
WORLD = "GS_World"

FORMATS = {
    'UHD': (3840, 2160), 'UHD_V': (2160, 3840),
    'IPHONE': (1320, 2868), 'IPHONE_HI': (2160, 4692),
    'HD': (1920, 1080), 'HD_V': (1080, 1920), 'SQUARE': (2160, 2160),
}

PALETTES = {
    'AURORA': ('Aurora', ['00F5A0', '00D9F5', '5B5BFF', 'C13BFF', 'FF4D9D']),
    'SUNSET': ('Sunset Chrome', ['FF2E63', 'FF7A00', 'FFD300', 'FF4FD8', '6A00F4']),
    'PEACH': ('Peach', ['FFB199', 'FF6F91', 'FFC75F', 'F9F871', 'FF9671']),
    'OCEAN': ('Deep Ocean', ['0B0033', '001BFF', '00A6FB', '00F0FF', '7B2FF7']),
    'ACID': ('Acid', ['CCFF00', '00FF85', '00E5FF', 'FF00C8', 'FFEA00']),
    'ICE': ('Mono Ice', ['FFFFFF', 'BFD7FF', '5E8BFF', '1B2A80', 'E8F0FF']),
    'INFRARED': ('Infrared', ['120024', '7A00FF', 'FF00A8', 'FF0040', 'FF5E00']),
}


def srgb(h):
    c = [int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4)]
    return tuple((x / 12.92) if x <= 0.04045 else ((x + 0.055) / 1.055) ** 2.4 for x in c)


# ---------------------------------------------------------------- node helpers
def N(t, kind, name=None, **kw):
    n = t.nodes.new(kind)
    if name:
        n.name = name
        n.label = name
    for k, v in kw.items():
        setattr(n, k, v)
    return n


def _plug(t, sock, a):
    if a is None:
        return
    if isinstance(a, (int, float, tuple, list)):
        sock.default_value = a
    else:
        t.links.new(a, sock)


def M(t, op, a=None, b=None, c=None, name=None, clamp=False):
    n = N(t, 'ShaderNodeMath', name, operation=op, use_clamp=clamp)
    for i, x in enumerate((a, b, c)):
        _plug(t, n.inputs[i], x)
    return n.outputs[0]


def VM(t, op, a=None, b=None, name=None):
    n = N(t, 'ShaderNodeVectorMath', name, operation=op)
    _plug(t, n.inputs[0], a)
    _plug(t, n.inputs[1], b)
    return n.outputs['Value'] if op in ('DISTANCE', 'LENGTH', 'DOT_PRODUCT') else n.outputs[0]


def VAL(t, name, v=0.0):
    n = N(t, 'ShaderNodeValue', name)
    n.outputs[0].default_value = v
    return n.outputs[0]


def XYZ(t, x=None, y=None, z=None, name=None):
    n = N(t, 'ShaderNodeCombineXYZ', name)
    for i, a in enumerate((x, y, z)):
        _plug(t, n.inputs[i], a)
    return n.outputs[0]


def SEP(t, v):
    n = N(t, 'ShaderNodeSeparateXYZ')
    t.links.new(v, n.inputs[0])
    return n.outputs


def S(socks, ident):
    for s in socks:
        if s.identifier == ident:
            return s
    raise KeyError(ident)


def tidy(t):
    for i, n in enumerate(t.nodes):
        n.location = ((i // 10) * 210, -(i % 10) * 150)


def sv(tree, name, v):
    n = tree.nodes.get(name) if tree else None
    if n is not None and abs(n.outputs[0].default_value - v) > 1e-9:
        n.outputs[0].default_value = v


def relink(tree, sel_name, src_name):
    sel = tree.nodes.get(sel_name)
    src = tree.nodes.get(src_name)
    if sel is None or src is None:
        return
    links = sel.inputs[0].links
    if links and links[0].from_node == src:
        return
    for l in list(links):
        tree.links.remove(l)
    tree.links.new(src.outputs[0], sel.inputs[0])


def set_ramp(node, cols, interp):
    cr = node.color_ramp
    if cr.interpolation != interp:
        cr.interpolation = interp
    el = cr.elements
    n = len(cols)
    same = len(el) == n
    if same:
        for i, c in enumerate(cols):
            if abs(el[i].position - i / (n - 1)) > 1e-5 or any(abs(el[i].color[k] - c[k]) > 1e-5 for k in range(3)):
                same = False
                break
    if same:
        return
    while len(el) > 1:
        el.remove(el[-1])
    el[0].position = 0.0
    el[0].color = (cols[0][0], cols[0][1], cols[0][2], 1.0)
    for i in range(1, n):
        e = el.new(i / (n - 1))
        e.color = (cols[i][0], cols[i][1], cols[i][2], 1.0)


def _nodes_on(idblock):
    try:
        idblock.use_nodes = True
    except Exception:
        pass


# ---------------------------------------------------------------- time group
def ensure_time_group(scene, rebuild=False):
    g = bpy.data.node_groups.get(NG_TIME)
    if g is not None and not rebuild and g.nodes.get('GS_Seconds'):
        return g
    if g is None:
        g = bpy.data.node_groups.new(NG_TIME, 'ShaderNodeTree')
    try:
        g.driver_remove('nodes["GS_Seconds"].outputs[0].default_value')
    except Exception:
        pass
    g.nodes.clear()
    g.interface.clear()
    for nm in ('Seconds', 'Phase', 'Theta', 'Cos', 'Sin', 'RPS'):
        g.interface.new_socket(name=nm, in_out='OUTPUT', socket_type='NodeSocketFloat')
    out = N(g, 'NodeGroupOutput', 'out')
    sec = VAL(g, 'GS_Seconds', 0.0)
    T = VAL(g, 'loop_seconds', 10.0)
    ph = M(g, 'DIVIDE', sec, T)
    th = M(g, 'MULTIPLY', ph, TAU)
    g.links.new(sec, out.inputs['Seconds'])
    g.links.new(ph, out.inputs['Phase'])
    g.links.new(th, out.inputs['Theta'])
    g.links.new(M(g, 'COSINE', th), out.inputs['Cos'])
    g.links.new(M(g, 'SINE', th), out.inputs['Sin'])
    g.links.new(M(g, 'DIVIDE', T, TAU), out.inputs['RPS'])
    fc = g.driver_add('nodes["GS_Seconds"].outputs[0].default_value')
    d = fc.driver
    d.type = 'SCRIPTED'
    v = d.variables.new()
    v.name = 'fps'
    v.type = 'SINGLE_PROP'
    v.targets[0].id_type = 'SCENE'
    v.targets[0].id = scene
    v.targets[0].data_path = 'render.fps'
    d.expression = 'frame / fps'
    tidy(g)
    return g


# ---------------------------------------------------------------- gradient material
ACCENTS = [(-0.9, 0.35, 1, 1, 0.0), (0.85, -0.3, -1, 2, 2.1), (0.1, 0.55, 2, -1, 4.0)]


def build_gradient_material(scene):
    mat = bpy.data.materials.get(MAT_GRAD) or bpy.data.materials.new(MAT_GRAD)
    _nodes_on(mat)
    t = mat.node_tree
    t.nodes.clear()
    tm = N(t, 'ShaderNodeGroup', 'time')
    tm.node_tree = ensure_time_group(scene)
    TH, COS, SIN, RPS, PH = (tm.outputs[k] for k in ('Theta', 'Cos', 'Sin', 'RPS', 'Phase'))
    tc = N(t, 'ShaderNodeTexCoord', 'coords')
    center = N(t, 'ShaderNodeCombineXYZ', 'center')
    p = VM(t, 'SUBTRACT', tc.outputs['Object'], center.outputs[0])
    ang = M(t, 'ADD', VAL(t, 'angle'),
            M(t, 'MULTIPLY', VAL(t, 'sway_amount'), M(t, 'SINE', M(t, 'MULTIPLY', TH, VAL(t, 'sway_cycles')))))
    rot = N(t, 'ShaderNodeVectorRotate', 'rotate', rotation_type='Z_AXIS')
    t.links.new(p, rot.inputs['Vector'])
    t.links.new(ang, rot.inputs['Angle'])
    pr = rot.outputs[0]
    seed = VAL(t, 'seed')

    # domain warp (morph)
    rw = M(t, 'MULTIPLY', VAL(t, 'warp_speed'), RPS)
    vw = VM(t, 'ADD', pr, XYZ(t, 0.0, 0.0, M(t, 'ADD', M(t, 'MULTIPLY', rw, COS), seed)))
    nw = N(t, 'ShaderNodeTexNoise', 'warp_noise', noise_dimensions='4D')
    t.links.new(vw, nw.inputs['Vector'])
    t.links.new(M(t, 'MULTIPLY', rw, SIN), nw.inputs['W'])
    t.links.new(VAL(t, 'warp_scale', 0.45), nw.inputs['Scale'])
    t.links.new(VAL(t, 'warp_detail'), nw.inputs['Detail'])
    amt = VAL(t, 'warp_amount')
    off = VM(t, 'MULTIPLY', VM(t, 'SUBTRACT', nw.outputs['Color'], (0.5, 0.5, 0.5)), XYZ(t, amt, amt, 0.0))
    pw = VM(t, 'ADD', pr, off)

    # flow noise (independent speed)
    rf = M(t, 'MULTIPLY', VAL(t, 'flow_speed'), RPS)
    vf = VM(t, 'ADD', pw, XYZ(t, 11.3, 4.7, M(t, 'ADD', M(t, 'MULTIPLY', rf, COS), M(t, 'ADD', seed, 37.0))))
    nf = N(t, 'ShaderNodeTexNoise', 'flow_noise', noise_dimensions='4D')
    t.links.new(vf, nf.inputs['Vector'])
    t.links.new(M(t, 'MULTIPLY', rf, SIN), nf.inputs['W'])
    t.links.new(VAL(t, 'flow_scale', 0.6), nf.inputs['Scale'])
    t.links.new(VAL(t, 'flow_detail'), nf.inputs['Detail'])
    fn = M(t, 'MULTIPLY', M(t, 'SUBTRACT', nf.outputs[0], 0.5), VAL(t, 'flow_amount'))

    # base shapes
    s = SEP(t, pw)
    sc = VAL(t, 'scale', 0.6)
    M(t, 'ADD', M(t, 'MULTIPLY', M(t, 'MULTIPLY', s[1], sc), 0.5), 0.5, name='shape_LINEAR')
    M(t, 'MULTIPLY', VM(t, 'LENGTH', pw), M(t, 'MULTIPLY', sc, 0.5), name='shape_RADIAL')
    M(t, 'DIVIDE', M(t, 'ABSOLUTE', M(t, 'ARCTAN2', s[1], s[0])), math.pi, name='shape_CONIC')
    M(t, 'ADD', M(t, 'MULTIPLY', M(t, 'SUBTRACT', nf.outputs[0], 0.5), M(t, 'MULTIPLY', sc, 1.6)), 0.5, name='shape_FLOW')
    sel = N(t, 'ShaderNodeMath', 'shape_sel', operation='ADD')
    sel.inputs[1].default_value = 0.0
    t.links.new(t.nodes['shape_LINEAR'].outputs[0], sel.inputs[0])
    f = M(t, 'ADD', sel.outputs[0], fn)

    # palette lookup (ping-pong keeps it continuous and loopable)
    u_raw = M(t, 'ADD', M(t, 'ADD', M(t, 'MULTIPLY', f, VAL(t, 'repeat', 1.0)), VAL(t, 'offset')),
              M(t, 'MULTIPLY', M(t, 'MULTIPLY', PH, 2.0), VAL(t, 'color_cycles')))
    u = M(t, 'PINGPONG', u_raw, 1.0)
    ramp = N(t, 'ShaderNodeValToRGB', 'palette')
    t.links.new(u, ramp.inputs[0])
    col = ramp.outputs[0]

    # accent blobs with their own orbits
    cyc = VAL(t, 'accent_cycles', 1.0)
    mot = VAL(t, 'accent_motion', 0.5)
    size = VAL(t, 'accent_size', 0.9)
    spread = VAL(t, 'accent_spread', 1.0)
    thc = M(t, 'MULTIPLY', TH, cyc)
    for i, (cx, cy, k, m, phi) in enumerate(ACCENTS, 1):
        a1 = M(t, 'ADD', M(t, 'MULTIPLY', thc, float(k)), phi)
        a2 = M(t, 'ADD', M(t, 'MULTIPLY', thc, float(m)), phi * 1.7)
        ax = M(t, 'ADD', M(t, 'MULTIPLY', spread, cx), M(t, 'MULTIPLY', mot, M(t, 'COSINE', a1)))
        ay = M(t, 'ADD', M(t, 'MULTIPLY', spread, cy), M(t, 'MULTIPLY', mot, M(t, 'SINE', a2)))
        d = VM(t, 'DISTANCE', pw, XYZ(t, ax, ay, 0.0))
        mr = N(t, 'ShaderNodeMapRange', interpolation_type='SMOOTHERSTEP')
        t.links.new(d, mr.inputs[0])
        mr.inputs[1].default_value = 0.0
        t.links.new(size, mr.inputs[2])
        mr.inputs[3].default_value = 1.0
        mr.inputs[4].default_value = 0.0
        fac = M(t, 'MULTIPLY', mr.outputs[0], VAL(t, 'accent_strength_%d' % i))
        rgb = N(t, 'ShaderNodeRGB', 'accent_color_%d' % i)
        mx = N(t, 'ShaderNodeMix', data_type='RGBA', blend_type='MIX')
        t.links.new(fac, S(mx.inputs, 'Factor_Float'))
        t.links.new(col, S(mx.inputs, 'A_Color'))
        t.links.new(rgb.outputs[0], S(mx.inputs, 'B_Color'))
        col = S(mx.outputs, 'Result_Color')

    # colour finishing
    hs = N(t, 'ShaderNodeHueSaturation', 'hsv')
    hue = M(t, 'FRACT', M(t, 'ADD', M(t, 'ADD', 0.5, VAL(t, 'hue_shift')), M(t, 'MULTIPLY', PH, VAL(t, 'hue_cycles'))))
    t.links.new(hue, hs.inputs['Hue'])
    t.links.new(VAL(t, 'saturation', 1.0), hs.inputs['Saturation'])
    t.links.new(VAL(t, 'brightness', 1.0), hs.inputs['Value'])
    t.links.new(col, hs.inputs['Color'])

    # surface: the gradient as a material
    hm = N(t, 'ShaderNodeMapRange', interpolation_type='SMOOTHSTEP')
    t.links.new(u, hm.inputs[0])
    bump = N(t, 'ShaderNodeBump', 'bump')
    bump.inputs['Distance'].default_value = 0.3
    t.links.new(hm.outputs[0], bump.inputs['Height'])
    t.links.new(VAL(t, 'relief', 0.3), bump.inputs['Strength'])
    bsdf = N(t, 'ShaderNodeBsdfPrincipled', 'surface')
    lit = N(t, 'ShaderNodeMix', 'lit_mix', data_type='RGBA', blend_type='MIX')
    t.links.new(VAL(t, 'lit', 0.15), S(lit.inputs, 'Factor_Float'))
    S(lit.inputs, 'A_Color').default_value = (0, 0, 0, 1)
    t.links.new(hs.outputs[0], S(lit.inputs, 'B_Color'))
    t.links.new(S(lit.outputs, 'Result_Color'), bsdf.inputs['Base Color'])
    t.links.new(hs.outputs[0], bsdf.inputs['Emission Color'])
    t.links.new(VAL(t, 'glow', 1.0), bsdf.inputs['Emission Strength'])
    t.links.new(bump.outputs[0], bsdf.inputs['Normal'])
    out = N(t, 'ShaderNodeOutputMaterial', 'output')
    t.links.new(bsdf.outputs[0], out.inputs['Surface'])
    tidy(t)
    return mat


# ---------------------------------------------------------------- glass material
def build_glass_material():
    mat = bpy.data.materials.get(MAT_GLASS) or bpy.data.materials.new(MAT_GLASS)
    _nodes_on(mat)
    t = mat.node_tree
    t.nodes.clear()
    tint = N(t, 'ShaderNodeRGB', 'tint')
    tint.outputs[0].default_value = (1, 1, 1, 1)
    pg = N(t, 'ShaderNodeBsdfPrincipled', 'glass')
    pg.inputs['Transmission Weight'].default_value = 1.0
    pg.inputs['Roughness'].default_value = 0.0
    t.links.new(tint.outputs[0], pg.inputs['Base Color'])
    # dispersion: one glass lobe per colour channel, each with its own IOR
    lobes = []
    for nm, c in (('disp_r', (1, 0, 0, 1)), ('disp_g', (0, 1, 0, 1)), ('disp_b', (0, 0, 1, 1))):
        g = N(t, 'ShaderNodeBsdfGlass', nm)
        mx = N(t, 'ShaderNodeMix', data_type='RGBA', blend_type='MULTIPLY')
        S(mx.inputs, 'Factor_Float').default_value = 1.0
        t.links.new(tint.outputs[0], S(mx.inputs, 'A_Color'))
        S(mx.inputs, 'B_Color').default_value = c
        t.links.new(S(mx.outputs, 'Result_Color'), g.inputs['Color'])
        lobes.append(g)
    a1 = N(t, 'ShaderNodeAddShader')
    t.links.new(lobes[0].outputs[0], a1.inputs[0])
    t.links.new(lobes[1].outputs[0], a1.inputs[1])
    a2 = N(t, 'ShaderNodeAddShader')
    t.links.new(a1.outputs[0], a2.inputs[0])
    t.links.new(lobes[2].outputs[0], a2.inputs[1])
    dm = N(t, 'ShaderNodeMixShader', 'disp_mix')
    dm.inputs[0].default_value = 0.0
    t.links.new(pg.outputs[0], dm.inputs[1])
    t.links.new(a2.outputs[0], dm.inputs[2])
    tr = N(t, 'ShaderNodeBsdfTransparent', 'clear')
    sm = N(t, 'ShaderNodeMixShader', 'strength_mix')
    sm.inputs[0].default_value = 1.0
    t.links.new(tr.outputs[0], sm.inputs[1])
    t.links.new(dm.outputs[0], sm.inputs[2])
    out = N(t, 'ShaderNodeOutputMaterial', 'output')
    t.links.new(sm.outputs[0], out.inputs['Surface'])
    t.links.new(VAL(t, 'thickness', 0.0), out.inputs['Thickness'])
    for k, v in (('use_raytrace_refraction', True), ('thickness_mode', 'SLAB'),
                 ('surface_render_method', 'DITHERED'), ('use_transparent_shadow', True),
                 ('use_backface_culling', False)):
        try:
            setattr(mat, k, v)
        except Exception:
            pass
    tidy(t)
    return mat


# ---------------------------------------------------------------- glass geometry (geometry nodes)
def build_glass_geo(mat):
    g = bpy.data.node_groups.get(NG_GLASS) or bpy.data.node_groups.new(NG_GLASS, 'GeometryNodeTree')
    g.nodes.clear()
    g.interface.clear()
    g.interface.new_socket(name='Geometry', in_out='OUTPUT', socket_type='NodeSocketGeometry')
    try:
        g.is_modifier = True
    except Exception:
        pass
    out = N(g, 'NodeGroupOutput', 'out')
    grid = N(g, 'GeometryNodeMeshGrid', 'grid')
    pos = N(g, 'GeometryNodeInputPosition')
    s = SEP(g, pos.outputs[0])
    x, y = s[0], s[1]
    tm = N(g, 'GeometryNodeInputSceneTime', 'scene_time')
    T = VAL(g, 'loop_seconds', 10.0)
    ph = M(g, 'DIVIDE', tm.outputs['Seconds'], T)
    th = M(g, 'MULTIPLY', ph, TAU)
    # wave: flutes undulate along their length
    wave = M(g, 'MULTIPLY', VAL(g, 'wave_amount'),
             M(g, 'SINE', M(g, 'MULTIPLY', TAU, M(g, 'ADD', M(g, 'MULTIPLY', y, VAL(g, 'wave_freq', 0.6)),
                                                   M(g, 'MULTIPLY', ph, VAL(g, 'wave_cycles', 1.0))))))
    # melt / ripple: looped 4D noise
    r = M(g, 'MULTIPLY', VAL(g, 'melt_speed', 0.2), M(g, 'DIVIDE', T, TAU))
    nz = N(g, 'ShaderNodeTexNoise', 'melt_noise', noise_dimensions='4D')
    g.links.new(XYZ(g, x, y, M(g, 'MULTIPLY', r, M(g, 'COSINE', th))), nz.inputs['Vector'])
    g.links.new(M(g, 'MULTIPLY', r, M(g, 'SINE', th)), nz.inputs['W'])
    g.links.new(VAL(g, 'melt_scale', 0.5), nz.inputs['Scale'])
    nz.inputs['Detail'].default_value = 0.0
    nzc = M(g, 'SUBTRACT', nz.outputs[0], 0.5)
    melt = M(g, 'MULTIPLY', nzc, VAL(g, 'melt_amount'))
    u = M(g, 'ADD', M(g, 'MULTIPLY', M(g, 'ADD', M(g, 'ADD', x, wave), melt), VAL(g, 'freq', 8.0)),
          M(g, 'MULTIPLY', ph, VAL(g, 'drift_cycles')))
    c = M(g, 'FRACT', u)
    q = M(g, 'SUBTRACT', M(g, 'MULTIPLY', c, 2.0), 1.0)
    q2 = M(g, 'MULTIPLY', q, q)
    M(g, 'SUBTRACT', 1.0, q2, name='prof_REEDED')
    M(g, 'ADD', q2, 0.0, name='prof_FLUTED')
    M(g, 'SUBTRACT', 0.5, M(g, 'MULTIPLY', 0.5, M(g, 'COSINE', M(g, 'MULTIPLY', c, TAU))), name='prof_SINE')
    M(g, 'SUBTRACT', 1.0, M(g, 'ABSOLUTE', q), name='prof_PRISM')
    M(g, 'ADD', c, 0.0, name='prof_SAW')
    M(g, 'MULTIPLY', c, 0.0, name='prof_FLAT')
    sel = N(g, 'ShaderNodeMath', 'profile_sel', operation='ADD')
    sel.inputs[1].default_value = 0.0
    g.links.new(g.nodes['prof_REEDED'].outputs[0], sel.inputs[0])
    dep = M(g, 'MULTIPLY', VAL(g, 'depth', 0.06),
            M(g, 'ADD', 1.0, M(g, 'MULTIPLY', VAL(g, 'breathe'), M(g, 'SINE', th))))
    z = M(g, 'ADD', M(g, 'MULTIPLY', sel.outputs[0], dep), M(g, 'MULTIPLY', nzc, VAL(g, 'ripple_amount')))
    sp = N(g, 'GeometryNodeSetPosition', 'set_pos')
    g.links.new(grid.outputs['Mesh'], sp.inputs['Geometry'])
    g.links.new(XYZ(g, x, y, z), sp.inputs['Position'])
    sm = N(g, 'GeometryNodeSetShadeSmooth', 'smooth')
    g.links.new(sp.outputs[0], sm.inputs[0])
    mt = N(g, 'GeometryNodeSetMaterial', 'set_mat')
    mt.inputs['Material'].default_value = mat
    g.links.new(sm.outputs[0], mt.inputs[0])
    g.links.new(mt.outputs[0], out.inputs[0])
    tidy(g)
    return g


# ---------------------------------------------------------------- world (procedural softbox environment)
def build_world(scene):
    w = bpy.data.worlds.get(WORLD) or bpy.data.worlds.new(WORLD)
    _nodes_on(w)
    scene.world = w
    t = w.node_tree
    t.nodes.clear()
    tm = N(t, 'ShaderNodeGroup', 'time')
    tm.node_tree = ensure_time_group(scene)
    tc = N(t, 'ShaderNodeTexCoord', 'coords')
    mp = N(t, 'ShaderNodeMapping', 'env_map')
    ang = M(t, 'ADD', VAL(t, 'env_rotation'), M(t, 'MULTIPLY', M(t, 'MULTIPLY', tm.outputs['Phase'], TAU), VAL(t, 'env_cycles')))
    t.links.new(tc.outputs['Generated'], mp.inputs['Vector'])
    t.links.new(XYZ(t, 0.5, 0.0, ang), mp.inputs['Rotation'])
    wv = N(t, 'ShaderNodeTexWave', 'env_wave', wave_type='BANDS', bands_direction='X', wave_profile='SIN')
    t.links.new(mp.outputs[0], wv.inputs['Vector'])
    t.links.new(VAL(t, 'env_scale', 2.0), wv.inputs['Scale'])
    wv.inputs['Distortion'].default_value = 1.5
    wv.inputs['Detail'].default_value = 1.0
    rp = N(t, 'ShaderNodeValToRGB', 'env_ramp')
    rp.color_ramp.elements[0].position = 0.35
    rp.color_ramp.elements[0].color = (0.01, 0.01, 0.01, 1)
    rp.color_ramp.elements[1].position = 0.8
    rp.color_ramp.elements[1].color = (1, 1, 1, 1)
    t.links.new(wv.outputs['Color'], rp.inputs[0])
    tint = N(t, 'ShaderNodeRGB', 'env_tint')
    tint.outputs[0].default_value = (1, 1, 1, 1)
    mx = N(t, 'ShaderNodeMix', data_type='RGBA', blend_type='MULTIPLY')
    S(mx.inputs, 'Factor_Float').default_value = 1.0
    t.links.new(rp.outputs[0], S(mx.inputs, 'A_Color'))
    t.links.new(tint.outputs[0], S(mx.inputs, 'B_Color'))
    bg = N(t, 'ShaderNodeBackground', 'background')
    t.links.new(S(mx.outputs, 'Result_Color'), bg.inputs['Color'])
    t.links.new(VAL(t, 'env_strength', 1.0), bg.inputs['Strength'])
    out = N(t, 'ShaderNodeOutputWorld', 'output')
    t.links.new(bg.outputs[0], out.inputs['Surface'])
    tidy(t)
    return w


# ---------------------------------------------------------------- scene
def _obj(name, data, coll):
    ob = bpy.data.objects.get(name)
    if ob is None:
        ob = bpy.data.objects.new(name, data)
    if ob.name not in coll.objects:
        for c in list(ob.users_collection):
            c.objects.unlink(ob)
        coll.objects.link(ob)
    return ob


def build_scene(scene):
    coll = bpy.data.collections.get(COLL) or bpy.data.collections.new(COLL)
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    ensure_time_group(scene, rebuild=True)
    gmat = build_gradient_material(scene)
    glmat = build_glass_material()
    geo = build_glass_geo(glmat)
    build_world(scene)

    me = bpy.data.meshes.get('GS_GradientMesh') or bpy.data.meshes.new('GS_GradientMesh')
    if not me.vertices:
        me.from_pydata([(-12, -12, 0), (12, -12, 0), (12, 12, 0), (-12, 12, 0)], [], [(0, 1, 2, 3)])
        me.update()
    ob = _obj(OBJ_GRAD, me, coll)
    if not ob.data.materials:
        ob.data.materials.append(gmat)
    else:
        ob.data.materials[0] = gmat
    ob.location = (0, 0, 0)

    gme = bpy.data.meshes.get('GS_GlassMesh') or bpy.data.meshes.new('GS_GlassMesh')
    gob = _obj(OBJ_GLASS, gme, coll)
    mod = gob.modifiers.get('GS_Glass') or gob.modifiers.new('GS_Glass', 'NODES')
    mod.node_group = geo
    if not gob.data.materials:
        gob.data.materials.append(glmat)
    try:
        gob.visible_shadow = False
    except Exception:
        pass

    cd = bpy.data.cameras.get('GS_CameraData') or bpy.data.cameras.new('GS_CameraData')
    cd.type = 'ORTHO'
    cd.ortho_scale = FRAME_LONG
    cd.clip_start = 0.1
    cd.clip_end = 100.0
    cam = _obj(OBJ_CAM, cd, coll)
    cam.location = (0, 0, 10)
    cam.rotation_euler = (0, 0, 0)
    scene.camera = cam

    rig = _obj(OBJ_RIG, None, coll)
    rig.empty_display_size = 0.5
    rig['sweep_cycles'] = 0.0
    rig['loop_seconds'] = 10.0
    for nm, energy in ((OBJ_KEY, 300.0), (OBJ_RIM, 120.0)):
        ld = bpy.data.lights.get(nm + 'Data') or bpy.data.lights.new(nm + 'Data', 'AREA')
        ld.energy = energy
        ld.shape = 'RECTANGLE'
        lo = _obj(nm, ld, coll)
        lo.parent = rig
    try:
        rig.driver_remove('rotation_euler', 2)
    except Exception:
        pass
    fc = rig.driver_add('rotation_euler', 2)
    d = fc.driver
    d.type = 'SCRIPTED'
    for nm, idt, idb, path in (('fps', 'SCENE', scene, 'render.fps'),
                               ('cyc', 'OBJECT', rig, '["sweep_cycles"]'),
                               ('T', 'OBJECT', rig, '["loop_seconds"]')):
        v = d.variables.new()
        v.name = nm
        v.type = 'SINGLE_PROP'
        v.targets[0].id_type = idt
        v.targets[0].id = idb
        v.targets[0].data_path = path
    d.expression = '6.2831853 * cyc * frame / (fps * T)'

    apply_output(scene)
    apply_profile(scene)
    apply_all(scene)


# ---------------------------------------------------------------- apply: properties -> scene
_LOCK = [0]


def _place_light(ob, az, el, dist):
    loc = Vector((dist * math.cos(el) * math.cos(az), dist * math.cos(el) * math.sin(az), dist * math.sin(el)))
    ob.location = loc
    ob.rotation_euler = (-loc).to_track_quat('-Z', 'Y').to_euler()


def apply_all(scene):
    p = scene.gradient_studio
    gm = bpy.data.materials.get(MAT_GRAD)
    if gm is None or gm.node_tree is None:
        return
    t = gm.node_tree
    ms = p.master_speed
    for k in ('angle', 'sway_amount', 'sway_cycles', 'seed', 'warp_scale', 'warp_detail', 'warp_amount',
              'flow_scale', 'flow_detail', 'flow_amount', 'scale', 'repeat', 'offset', 'color_cycles',
              'accent_cycles', 'accent_motion', 'accent_size', 'accent_spread', 'hue_shift', 'hue_cycles',
              'saturation', 'brightness', 'relief', 'glow', 'lit'):
        sv(t, k, float(getattr(p, k)))
    sv(t, 'warp_speed', p.warp_speed * ms)
    sv(t, 'flow_speed', p.flow_speed * ms)
    c = t.nodes.get('center')
    if c:
        c.inputs[0].default_value = p.center_x
        c.inputs[1].default_value = p.center_y
    relink(t, 'shape_sel', 'shape_' + p.shape)
    cols = [tuple(getattr(p, 'col%d' % i)) for i in range(1, p.palette_count + 1)]
    if t.nodes.get('palette'):
        set_ramp(t.nodes['palette'], cols, p.ramp_interp)
    for i in (1, 2, 3):
        on = p.accents_on and i <= p.accent_count
        sv(t, 'accent_strength_%d' % i, p.accent_strength if on else 0.0)
        n = t.nodes.get('accent_color_%d' % i)
        if n:
            a = getattr(p, 'accent%d' % i)
            n.outputs[0].default_value = (a[0], a[1], a[2], 1.0)
    b = t.nodes.get('surface')
    if b:
        b.inputs['Metallic'].default_value = p.metallic
        b.inputs['Roughness'].default_value = max(0.0, 1.0 - p.gloss)
        b.inputs['Coat Weight'].default_value = p.coat
        b.inputs['Coat Roughness'].default_value = 0.04
        b.inputs['Thin Film Thickness'].default_value = p.surf_irid

    sv(bpy.data.node_groups.get(NG_TIME), 'loop_seconds', p.loop_seconds)

    # glass material
    glm = bpy.data.materials.get(MAT_GLASS)
    if glm and glm.node_tree:
        g = glm.node_tree
        film = p.irid_thickness if p.iridescence else 0.0
        pg = g.nodes.get('glass')
        if pg:
            pg.inputs['IOR'].default_value = p.ior
            pg.inputs['Roughness'].default_value = p.frost
            pg.inputs['Thin Film Thickness'].default_value = film
            pg.inputs['Thin Film IOR'].default_value = 1.33
        for nm, k in (('disp_r', -1.0), ('disp_g', 0.0), ('disp_b', 1.0)):
            n = g.nodes.get(nm)
            if n:
                n.inputs['IOR'].default_value = max(1.0, p.ior + k * p.dispersion)
                n.inputs['Roughness'].default_value = p.frost
                n.inputs['Thin Film Thickness'].default_value = film
                n.inputs['Thin Film IOR'].default_value = 1.33
        n = g.nodes.get('tint')
        if n:
            n.outputs[0].default_value = (p.tint[0], p.tint[1], p.tint[2], 1.0)
        n = g.nodes.get('disp_mix')
        if n:
            n.inputs[0].default_value = 1.0 if p.dispersion > 0.0005 else 0.0
        n = g.nodes.get('strength_mix')
        if n:
            n.inputs[0].default_value = p.glass_strength
        sv(g, 'thickness', p.eevee_thickness)

    # glass geometry
    geo = bpy.data.node_groups.get(NG_GLASS)
    if geo:
        freq = p.flutes / FRAME_LONG
        nribs = int(math.ceil(SLAB * freq / 2.0)) * 2
        flat = p.glass_type == 'FLAT'
        morph = p.wave_amount > 0 or p.melt_amount > 0 or p.ripple_amount > 0
        res = 24 if nribs <= 60 else (16 if nribs <= 120 else 10)
        vx = (300 if p.ripple_amount > 0 else 2) if flat else min(nribs * res, 2400) + 1
        vy = 160 if morph else 2
        grid = geo.nodes.get('grid')
        if grid:
            grid.inputs['Size X'].default_value = nribs / freq
            grid.inputs['Size Y'].default_value = SLAB
            if grid.inputs['Vertices X'].default_value != vx:
                grid.inputs['Vertices X'].default_value = vx
            if grid.inputs['Vertices Y'].default_value != vy:
                grid.inputs['Vertices Y'].default_value = vy
        sv(geo, 'freq', freq)
        sv(geo, 'loop_seconds', p.loop_seconds)
        sv(geo, 'melt_speed', p.melt_speed * ms)
        for k in ('depth', 'breathe', 'wave_amount', 'wave_freq', 'wave_cycles', 'melt_amount',
                  'melt_scale', 'ripple_amount', 'drift_cycles'):
            sv(geo, k, float(getattr(p, k)))
        relink(geo, 'profile_sel', 'prof_' + p.glass_type)
    gob = bpy.data.objects.get(OBJ_GLASS)
    if gob:
        gob.location = (0.0, 0.0, p.gap)
        gob.rotation_euler = (0.0, 0.0, p.glass_angle)
        gob.hide_render = not p.glass_on
        gob.hide_viewport = not p.glass_on

    # world and lights
    w = bpy.data.worlds.get(WORLD)
    if w and w.node_tree:
        wt = w.node_tree
        for k in ('env_strength', 'env_rotation', 'env_cycles', 'env_scale'):
            sv(wt, k, float(getattr(p, k)))
        n = wt.nodes.get('env_tint')
        if n:
            n.outputs[0].default_value = (p.env_tint[0], p.env_tint[1], p.env_tint[2], 1.0)
    rig = bpy.data.objects.get(OBJ_RIG)
    if rig:
        rig['sweep_cycles'] = float(p.sweep_cycles)
        rig['loop_seconds'] = float(p.loop_seconds)
        rig.update_tag()
    key = bpy.data.objects.get(OBJ_KEY)
    if key:
        _place_light(key, p.key_azimuth, p.key_elevation, 6.0)
        key.data.energy = p.key_power
        key.data.color = p.key_color
        key.data.size = p.key_size
        key.data.size_y = p.key_size * 0.5
    rim = bpy.data.objects.get(OBJ_RIM)
    if rim:
        _place_light(rim, p.key_azimuth + math.pi, math.radians(25.0), 6.0)
        rim.data.energy = p.rim_power
        rim.data.color = p.rim_color
        rim.data.size = 2.0
        rim.data.size_y = 4.0

    vs = scene.view_settings
    try:
        vs.view_transform = {'STANDARD': 'Standard', 'AGX': 'AgX', 'KHRONOS': 'Khronos PBR Neutral'}[p.view]
        vs.look = 'None'
    except Exception:
        pass
    vs.exposure = p.exposure


def apply_output(scene):
    p = scene.gradient_studio
    r = scene.render
    w, h = FORMATS[p.fmt]
    r.resolution_x = w
    r.resolution_y = h
    r.resolution_percentage = 50 if p.quality == 'DRAFT' else 100
    fps = int(p.fps)
    r.fps = fps
    r.fps_base = 1.0
    scene.frame_start = 1
    scene.frame_end = max(1, int(round(p.loop_seconds * fps)))
    r.dither_intensity = p.dither
    r.film_transparent = False
    cam = bpy.data.objects.get(OBJ_CAM)
    if cam and cam.data:
        cam.data.ortho_scale = FRAME_LONG
    name = p.fmt.lower()
    ims = r.image_settings
    try:
        if p.output in ('PNG16', 'EXR'):
            try:
                ims.media_type = 'IMAGE'
            except Exception:
                pass
            if p.output == 'PNG16':
                ims.file_format = 'PNG'
                ims.color_mode = 'RGB'
                ims.color_depth = '16'
                ims.compression = 15
            else:
                ims.file_format = 'OPEN_EXR'
                ims.color_mode = 'RGB'
                ims.color_depth = '16'
                ims.exr_codec = 'ZIP'
            r.filepath = '//renders/%s/frame_' % name
        else:
            try:
                ims.media_type = 'VIDEO'
            except Exception:
                pass
            ims.file_format = 'FFMPEG'
            if p.output == 'PRORES':
                r.ffmpeg.format = 'QUICKTIME'
                r.ffmpeg.codec = 'PRORES'
                r.ffmpeg.ffmpeg_prores_profile = '422_HQ'
            else:
                r.ffmpeg.format = 'MPEG4'
                r.ffmpeg.codec = 'H265'
                r.ffmpeg.constant_rate_factor = 'HIGH'
                try:
                    ims.color_depth = '10'
                except Exception:
                    pass
            r.filepath = '//renders/%s_' % name
    except Exception as e:
        print('Gradient Studio: output settings', e)


def detect_profile():
    if platform.system() == 'Darwin':
        return 'MAC'
    try:
        cp = bpy.context.preferences.addons['cycles'].preferences
        for ty in ('OPTIX', 'CUDA'):
            try:
                if cp.get_devices_for_type(ty):
                    return 'RTX'
            except Exception:
                pass
    except Exception:
        pass
    return 'CPU'


def _set_compute(ty):
    try:
        cp = bpy.context.preferences.addons['cycles'].preferences
        cp.compute_device_type = ty
        try:
            cp.refresh_devices()
        except Exception:
            cp.get_devices()
        for d in cp.devices:
            d.use = (d.type == ty)
        return True
    except Exception as e:
        print('Gradient Studio: compute device', ty, e)
        return False


def apply_profile(scene):
    p = scene.gradient_studio
    prof = p.profile if p.profile != 'AUTO' else detect_profile()
    final = p.quality == 'FINAL'
    try:
        scene.render.engine = 'CYCLES' if p.engine == 'CYCLES' else 'BLENDER_EEVEE'
    except Exception as e:
        print('Gradient Studio: engine', e)
    ee = scene.eevee
    for k, v in (('taa_render_samples', 128 if final else 32), ('taa_samples', 16), ('use_raytracing', True),
                 ('ray_tracing_method', 'SCREEN'), ('use_overscan', True), ('overscan_size', 15.0)):
        try:
            setattr(ee, k, v)
        except Exception:
            pass
    try:
        ro = ee.ray_tracing_options
        ro.resolution_scale = '1'
        ro.trace_max_roughness = 0.5
        ro.screen_trace_quality = 1.0 if final else 0.5
    except Exception:
        pass
    if not hasattr(scene, 'cycles'):
        return prof
    cy = scene.cycles
    samples = {'MAC': (48, 192), 'MAC_GPU': (48, 192), 'RTX': (96, 384), 'CPU': (32, 128)}[prof][1 if final else 0]
    cy.samples = samples
    cy.use_adaptive_sampling = True
    cy.adaptive_threshold = 0.01 if final else 0.05
    cy.use_denoising = True
    cy.max_bounces = 8
    cy.transmission_bounces = 8
    cy.glossy_bounces = 4
    cy.preview_samples = 32
    try:
        cy.use_preview_denoising = True
    except Exception:
        pass
    scene.render.use_persistent_data = False
    gpu = False
    if prof == 'MAC_GPU':
        gpu = _set_compute('METAL')
    elif prof == 'RTX':
        gpu = _set_compute('OPTIX') or _set_compute('CUDA')
    cy.device = 'GPU' if gpu else 'CPU'
    for den in ('OPENIMAGEDENOISE', 'OPTIX'):
        try:
            cy.denoiser = den
            break
        except Exception:
            pass
    try:
        cy.denoising_use_gpu = gpu
    except Exception:
        pass
    return prof


def _upd(self, context):
    if _LOCK[0] == 0:
        apply_all(self.id_data)


def _upd_out(self, context):
    if _LOCK[0] == 0:
        sc = self.id_data
        apply_output(sc)
        apply_profile(sc)
        apply_all(sc)


def _upd_palette(self, context):
    hexes = PALETTES[self.palette][1]
    _LOCK[0] += 1
    try:
        self.palette_count = len(hexes)
        for i, h in enumerate(hexes, 1):
            setattr(self, 'col%d' % i, srgb(h))
    finally:
        _LOCK[0] -= 1
    _upd(self, context)


LOOKS = {
    'AURORA_FLUTE': ('Aurora Flute', dict(
        palette='AURORA', shape='LINEAR', angle=0.6, scale=0.6, repeat=1.0, warp_amount=0.9, warp_scale=0.45,
        flow_amount=0.35, metallic=0.0, gloss=0.6, coat=0.3, glow=1.0, lit=0.15, relief=0.3, accents_on=True,
        glass_on=True, glass_type='REEDED', flutes=28, depth=0.06, frost=0.0, glass_angle=0.0,
        ripple_amount=0.0, wave_amount=0.0, iridescence=False, dispersion=0.0)),
    'MOLTEN_CHROME': ('Molten Chrome', dict(
        palette='SUNSET', shape='FLOW', scale=0.6, repeat=1.0, warp_amount=1.2, warp_scale=0.35,
        flow_amount=0.5, metallic=1.0, gloss=0.85, coat=0.6, glow=0.55, lit=1.0, relief=0.5, accents_on=True,
        glass_on=False, env_strength=1.6)),
    'PEACH_FLUTED': ('Peach Fluted', dict(
        palette='PEACH', shape='RADIAL', scale=0.7, repeat=1.0, warp_amount=0.6, warp_scale=0.5,
        flow_amount=0.25, metallic=0.0, gloss=0.5, coat=0.2, glow=1.0, lit=0.15, relief=0.2, accents_on=True,
        glass_on=True, glass_type='FLUTED', flutes=14, depth=0.1, frost=0.06, glass_angle=0.0,
        ripple_amount=0.0, wave_amount=0.0, iridescence=False, dispersion=0.0)),
    'LIQUID_GLASS': ('Liquid Glass', dict(
        palette='OCEAN', shape='CONIC', scale=0.6, repeat=1.0, warp_amount=1.0, warp_scale=0.4,
        flow_amount=0.4, metallic=0.0, gloss=0.7, coat=0.4, glow=1.0, lit=0.15, relief=0.3, accents_on=True,
        glass_on=True, glass_type='FLAT', ripple_amount=0.35, melt_scale=0.7, melt_speed=0.25,
        frost=0.0, iridescence=True, irid_thickness=420.0, dispersion=0.03)),
    'PRISM_ACID': ('Prism Acid', dict(
        palette='ACID', shape='LINEAR', angle=1.2, scale=0.7, repeat=1.5, warp_amount=0.8, warp_scale=0.5,
        flow_amount=0.3, metallic=0.0, gloss=0.6, coat=0.3, glow=1.0, lit=0.15, relief=0.3, accents_on=False,
        glass_on=True, glass_type='PRISM', flutes=40, depth=0.04, frost=0.0, glass_angle=0.5,
        ripple_amount=0.0, wave_amount=0.05, iridescence=False, dispersion=0.04)),
}


def apply_look(scene, key):
    p = scene.gradient_studio
    _LOCK[0] += 1
    try:
        for k, v in LOOKS[key][1].items():
            setattr(p, k, v)
    finally:
        _LOCK[0] -= 1
    apply_all(scene)


# ---------------------------------------------------------------- properties
def _f(name, default, lo, hi, upd=_upd, **kw):
    return FloatProperty(name=name, default=default, min=lo, max=hi, update=upd, **kw)


def _i(name, default, lo, hi, upd=_upd, **kw):
    return IntProperty(name=name, default=default, min=lo, max=hi, update=upd, **kw)


def _c(name, hexcol):
    return FloatVectorProperty(name=name, subtype='COLOR', size=3, min=0.0, max=1.0, default=srgb(hexcol), update=_upd)


class GS_Props(bpy.types.PropertyGroup):
    look: EnumProperty(name='Look', items=[(k, v[0], '') for k, v in LOOKS.items()])
    # gradient
    shape: EnumProperty(name='Type', update=_upd, default='LINEAR', items=[
        ('LINEAR', 'Linear', ''), ('RADIAL', 'Radial', ''), ('CONIC', 'Conic', ''), ('FLOW', 'Flow field', '')])
    angle: _f('Direction', 0.6, -TAU, TAU, subtype='ANGLE')
    scale: _f('Scale', 0.6, 0.05, 5.0)
    repeat: _f('Palette repeats', 1.0, 0.1, 8.0)
    offset: _f('Palette offset', 0.0, -2.0, 2.0)
    center_x: _f('Centre X', 0.0, -3.0, 3.0)
    center_y: _f('Centre Y', 0.0, -3.0, 3.0)
    warp_amount: _f('Warp amount', 0.9, 0.0, 4.0)
    warp_scale: _f('Warp scale', 0.45, 0.02, 4.0)
    warp_detail: _f('Warp detail', 0.0, 0.0, 6.0)
    flow_amount: _f('Flow amount', 0.35, 0.0, 3.0)
    flow_scale: _f('Flow scale', 0.6, 0.02, 4.0)
    flow_detail: _f('Flow detail', 0.0, 0.0, 6.0)
    seed: _i('Seed', 0, 0, 9999)
    # colours
    palette: EnumProperty(name='Palette', update=_upd_palette, items=[(k, v[0], '') for k, v in PALETTES.items()])
    palette_count: _i('Colours', 5, 2, 6)
    col1: _c('Colour 1', '00F5A0')
    col2: _c('Colour 2', '00D9F5')
    col3: _c('Colour 3', '5B5BFF')
    col4: _c('Colour 4', 'C13BFF')
    col5: _c('Colour 5', 'FF4D9D')
    col6: _c('Colour 6', 'FFD300')
    ramp_interp: EnumProperty(name='Blend', update=_upd, default='B_SPLINE', items=[
        ('B_SPLINE', 'Silky (B-spline)', ''), ('EASE', 'Ease', ''), ('CARDINAL', 'Cardinal', ''), ('LINEAR', 'Linear', '')])
    saturation: _f('Saturation', 1.0, 0.0, 2.0)
    brightness: _f('Brightness', 1.0, 0.0, 2.0)
    hue_shift: _f('Hue shift', 0.0, -0.5, 0.5)
    # dynamics
    loop_seconds: _f('Loop length (s)', 10.0, 1.0, 120.0, upd=_upd_out)
    master_speed: _f('Master speed', 1.0, 0.0, 5.0)
    warp_speed: _f('Morph speed', 0.25, 0.0, 3.0)
    flow_speed: _f('Flow speed', 0.15, 0.0, 3.0)
    color_cycles: _i('Colour cycles / loop', 1, -8, 8)
    hue_cycles: _i('Hue rotations / loop', 0, -4, 4)
    sway_amount: _f('Direction sway', math.radians(10.0), 0.0, math.pi, subtype='ANGLE')
    sway_cycles: _i('Sway cycles / loop', 1, 0, 6)
    # accents
    accents_on: BoolProperty(name='Accent blobs', default=True, update=_upd)
    accent_count: _i('Count', 3, 1, 3)
    accent1: _c('Accent 1', 'FFE14D')
    accent2: _c('Accent 2', 'FF3D7F')
    accent3: _c('Accent 3', '2B6BFF')
    accent_size: _f('Size', 1.1, 0.05, 4.0)
    accent_strength: _f('Strength', 0.65, 0.0, 1.0)
    accent_spread: _f('Spread', 1.0, 0.0, 3.0)
    accent_motion: _f('Orbit size', 0.5, 0.0, 3.0)
    accent_cycles: _i('Orbits / loop', 1, 0, 6)
    # surface
    glow: _f('Self glow', 1.0, 0.0, 4.0)
    lit: _f('Lit by lights', 0.15, 0.0, 1.0)
    metallic: _f('Metallic / chrome', 0.0, 0.0, 1.0)
    gloss: _f('Gloss', 0.6, 0.0, 1.0)
    coat: _f('Clear coat', 0.3, 0.0, 1.0)
    relief: _f('Relief', 0.3, 0.0, 3.0)
    surf_irid: _f('Surface iridescence (nm)', 0.0, 0.0, 1200.0)
    # glass
    glass_on: BoolProperty(name='Glass layer', default=True, update=_upd)
    glass_type: EnumProperty(name='Shape', update=_upd, default='REEDED', items=[
        ('REEDED', 'Reeded (convex ribs)', ''), ('FLUTED', 'Fluted (concave grooves)', ''),
        ('SINE', 'Wave', ''), ('PRISM', 'Prism', ''), ('SAW', 'Sawtooth', ''), ('FLAT', 'Flat / liquid', '')])
    flutes: _i('Ribs across frame', 28, 1, 200)
    depth: _f('Rib depth', 0.06, 0.0, 0.6)
    glass_angle: _f('Rib angle', 0.0, -math.pi, math.pi, subtype='ANGLE')
    gap: _f('Distance to gradient', 1.0, 0.0, 4.0)
    ior: _f('Refraction (IOR)', 1.5, 1.0, 2.6)
    frost: _f('Frost', 0.0, 0.0, 1.0)
    glass_strength: _f('Glass opacity', 1.0, 0.0, 1.0)
    tint: _c('Tint', 'FFFFFF')
    dispersion: _f('Dispersion', 0.0, 0.0, 0.3)
    iridescence: BoolProperty(name='Iridescence', default=False, update=_upd)
    irid_thickness: _f('Film thickness (nm)', 450.0, 50.0, 1500.0)
    eevee_thickness: _f('EEVEE thickness', 0.0, 0.0, 2.0)
    drift_cycles: _i('Rib drift / loop', 0, -8, 8)
    wave_amount: _f('Wave amount', 0.0, 0.0, 0.6)
    wave_freq: _f('Wave frequency', 0.6, 0.0, 4.0)
    wave_cycles: _i('Wave cycles / loop', 1, -6, 6)
    melt_amount: _f('Melt amount', 0.0, 0.0, 1.0)
    ripple_amount: _f('Ripple height', 0.0, 0.0, 1.0)
    melt_scale: _f('Melt / ripple scale', 0.5, 0.05, 4.0)
    melt_speed: _f('Melt / ripple speed', 0.2, 0.0, 3.0)
    breathe: _f('Depth breathing', 0.0, 0.0, 1.0)
    # light
    env_strength: _f('Environment', 1.0, 0.0, 8.0)
    env_rotation: _f('Env rotation', 0.0, -TAU, TAU, subtype='ANGLE')
    env_scale: _f('Env band density', 2.0, 0.2, 12.0)
    env_cycles: _i('Env turns / loop', 0, -4, 4)
    env_tint: _c('Env tint', 'FFFFFF')
    key_power: _f('Key light (W)', 150.0, 0.0, 5000.0)
    key_azimuth: _f('Key direction', math.radians(35.0), -TAU, TAU, subtype='ANGLE')
    key_elevation: _f('Key height', math.radians(50.0), 0.05, 1.55, subtype='ANGLE')
    key_size: _f('Key size', 3.0, 0.1, 12.0)
    key_color: _c('Key colour', 'FFFFFF')
    rim_power: _f('Rim light (W)', 120.0, 0.0, 5000.0)
    rim_color: _c('Rim colour', 'BFD7FF')
    sweep_cycles: _i('Light sweeps / loop', 0, -4, 4)
    exposure: _f('Exposure', 0.0, -4.0, 4.0)
    view: EnumProperty(name='Colour look', update=_upd, default='STANDARD', items=[
        ('STANDARD', 'Standard (full chroma)', ''), ('AGX', 'AgX (filmic)', ''), ('KHRONOS', 'Khronos Neutral', '')])
    # render
    fmt: EnumProperty(name='Format', update=_upd_out, default='UHD', items=[
        ('UHD', '4K UHD 3840x2160', ''), ('UHD_V', '4K vertical 2160x3840', ''),
        ('IPHONE', 'iPhone screen 1320x2868', ''), ('IPHONE_HI', 'iPhone hi-res 2160x4692', ''),
        ('HD', 'HD 1920x1080', ''), ('HD_V', 'HD vertical 1080x1920', ''), ('SQUARE', 'Square 2160', '')])
    fps: EnumProperty(name='Frame rate', update=_upd_out, default='60', items=[('24', '24', ''), ('30', '30', ''), ('60', '60', '')])
    quality: EnumProperty(name='Quality', update=_upd_out, default='DRAFT', items=[
        ('DRAFT', 'Draft (50%, low samples)', ''), ('FINAL', 'Final (100%)', '')])
    engine: EnumProperty(name='Engine', update=_upd_out, default='CYCLES', items=[('EEVEE', 'EEVEE (fast)', ''), ('CYCLES', 'Cycles (reference)', '')])
    profile: EnumProperty(name='Machine', update=_upd_out, default='AUTO', items=[
        ('AUTO', 'Auto-detect', ''), ('MAC', 'Mac (CPU, safe)', ''), ('MAC_GPU', 'Mac (Metal GPU)', ''),
        ('RTX', 'NVIDIA RTX (OptiX)', ''), ('CPU', 'CPU only', '')])
    output: EnumProperty(name='Output', update=_upd_out, default='PNG16', items=[
        ('PNG16', 'PNG sequence 16-bit (master)', ''), ('EXR', 'EXR sequence', ''),
        ('PRORES', 'ProRes 422 HQ video', ''), ('H265', 'H.265 10-bit video', '')])
    dither: _f('Anti-banding dither', 1.0, 0.0, 2.0, upd=_upd_out)


# ---------------------------------------------------------------- operators
class GS_OT_build(bpy.types.Operator):
    bl_idname = 'gs.build'
    bl_label = 'Build / Rebuild Scene'
    bl_description = 'Create or rebuild the Gradient Studio scene objects and node trees (settings are kept)'

    def execute(self, context):
        build_scene(context.scene)
        return {'FINISHED'}


class GS_OT_apply_look(bpy.types.Operator):
    bl_idname = 'gs.apply_look'
    bl_label = 'Apply Look'

    def execute(self, context):
        apply_look(context.scene, context.scene.gradient_studio.look)
        return {'FINISHED'}


class GS_OT_seed(bpy.types.Operator):
    bl_idname = 'gs.seed'
    bl_label = 'Random Seed'

    def execute(self, context):
        context.scene.gradient_studio.seed = random.randint(0, 9999)
        return {'FINISHED'}


class GS_OT_preview(bpy.types.Operator):
    bl_idname = 'gs.preview'
    bl_label = 'Camera Preview'
    bl_description = 'Switch 3D viewports to the camera in rendered mode'

    def execute(self, context):
        for area in context.screen.areas:
            if area.type == 'VIEW_3D':
                sp = area.spaces.active
                sp.shading.type = 'RENDERED'
                sp.region_3d.view_perspective = 'CAMERA'
                sp.overlay.show_overlays = False
        return {'FINISHED'}


_SAVED = {}


def _gs_restore(*args):
    sc = bpy.data.scenes.get(_SAVED.get('scene', ''))
    if sc:
        sc.render.engine = _SAVED['engine']
        sc.render.resolution_percentage = _SAVED['pct']
        sc.cycles.samples = _SAVED['samples']
    for hl in (bpy.app.handlers.render_complete, bpy.app.handlers.render_cancel):
        for h in list(hl):
            if getattr(h, '__name__', '') == '_gs_restore':
                hl.remove(h)


class GS_OT_cycles_check(bpy.types.Operator):
    bl_idname = 'gs.cycles_check'
    bl_label = 'Cycles Check Still'
    bl_description = 'Render the current frame small in Cycles to compare against EEVEE, then restore settings'

    def execute(self, context):
        sc = context.scene
        _SAVED.update(scene=sc.name, engine=sc.render.engine, pct=sc.render.resolution_percentage, samples=sc.cycles.samples)
        sc.render.engine = 'CYCLES'
        sc.render.resolution_percentage = 25
        sc.cycles.samples = 64
        bpy.app.handlers.render_complete.append(_gs_restore)
        bpy.app.handlers.render_cancel.append(_gs_restore)
        bpy.ops.render.render('INVOKE_DEFAULT', write_still=False)
        return {'FINISHED'}


class GS_OT_render(bpy.types.Operator):
    bl_idname = 'gs.render'
    bl_label = 'Render'
    animation: BoolProperty(default=False)

    def execute(self, context):
        sc = context.scene
        apply_output(sc)
        apply_profile(sc)
        if self.animation:
            bpy.ops.render.render('INVOKE_DEFAULT', animation=True)
        else:
            bpy.ops.render.render('INVOKE_DEFAULT', write_still=False)
        return {'FINISHED'}


# ---------------------------------------------------------------- panels
class _GSPanel:
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = 'Gradient Studio'


def _col(layout, p, names):
    col = layout.column(align=True)
    for nm in names:
        if nm is None:
            col = layout.column(align=True)
        else:
            col.prop(p, nm)
    return col


class GS_PT_main(_GSPanel, bpy.types.Panel):
    bl_label = 'Gradient Studio'
    bl_idname = 'GS_PT_main'

    def draw(self, context):
        l = self.layout
        p = context.scene.gradient_studio
        if bpy.data.objects.get(OBJ_GRAD) is None:
            l.operator('gs.build', text='Build Scene', icon='ADD')
            return
        row = l.row(align=True)
        row.prop(p, 'look', text='')
        row.operator('gs.apply_look', text='Apply', icon='CHECKMARK')
        row = l.row(align=True)
        row.operator('gs.preview', icon='RESTRICT_VIEW_OFF')
        row.operator('gs.build', text='Rebuild', icon='FILE_REFRESH')


class _Sub(_GSPanel):
    bl_parent_id = 'GS_PT_main'
    bl_options = {'DEFAULT_CLOSED'}
    names = ()

    def draw(self, context):
        self.layout.use_property_split = True
        self.layout.use_property_decorate = False
        _col(self.layout, context.scene.gradient_studio, self.names)


class GS_PT_gradient(_Sub, bpy.types.Panel):
    bl_label = 'Gradient'
    bl_idname = 'GS_PT_gradient'
    bl_options = set()
    names = ('shape', 'angle', 'scale', 'repeat', 'offset', None, 'center_x', 'center_y', None,
             'warp_amount', 'warp_scale', 'warp_detail', None, 'flow_amount', 'flow_scale', 'flow_detail', None, 'seed')

    def draw(self, context):
        _Sub.draw(self, context)
        self.layout.operator('gs.seed', icon='FILE_REFRESH')


class GS_PT_colours(_Sub, bpy.types.Panel):
    bl_label = 'Colours'
    bl_idname = 'GS_PT_colours'
    bl_options = set()

    def draw(self, context):
        l = self.layout
        l.use_property_split = True
        l.use_property_decorate = False
        p = context.scene.gradient_studio
        col = l.column(align=True)
        col.prop(p, 'palette')
        col.prop(p, 'palette_count')
        for i in range(1, p.palette_count + 1):
            col.prop(p, 'col%d' % i)
        _col(l, p, ('ramp_interp', 'saturation', 'brightness', 'hue_shift'))


class GS_PT_dynamics(_Sub, bpy.types.Panel):
    bl_label = 'Dynamics'
    bl_idname = 'GS_PT_dynamics'
    bl_options = set()
    names = ('loop_seconds', 'master_speed', None, 'warp_speed', 'flow_speed', None, 'color_cycles', 'hue_cycles', None,
             'sway_amount', 'sway_cycles')


class GS_PT_accents(_Sub, bpy.types.Panel):
    bl_label = 'Accent Blobs'
    bl_idname = 'GS_PT_accents'
    names = ('accents_on', 'accent_count', 'accent1', 'accent2', 'accent3', None, 'accent_size', 'accent_strength',
             'accent_spread', None, 'accent_motion', 'accent_cycles')


class GS_PT_surface(_Sub, bpy.types.Panel):
    bl_label = 'Surface (gradient as material)'
    bl_idname = 'GS_PT_surface'
    names = ('glow', 'lit', 'metallic', 'gloss', 'coat', 'relief', 'surf_irid')


class GS_PT_glass(_Sub, bpy.types.Panel):
    bl_label = 'Glass'
    bl_idname = 'GS_PT_glass'
    bl_options = set()
    names = ('glass_on', 'glass_type', 'flutes', 'depth', 'glass_angle', 'gap', None, 'ior', 'frost', 'glass_strength',
             'tint', None, 'dispersion', 'iridescence', 'irid_thickness', 'eevee_thickness')


class GS_PT_glass_morph(_Sub, bpy.types.Panel):
    bl_label = 'Glass Morph'
    bl_idname = 'GS_PT_glass_morph'
    names = ('drift_cycles', 'breathe', None, 'wave_amount', 'wave_freq', 'wave_cycles', None, 'melt_amount',
             'ripple_amount', 'melt_scale', 'melt_speed')


class GS_PT_light(_Sub, bpy.types.Panel):
    bl_label = 'Light'
    bl_idname = 'GS_PT_light'
    names = ('env_strength', 'env_rotation', 'env_scale', 'env_cycles', 'env_tint', None, 'key_power', 'key_azimuth',
             'key_elevation', 'key_size', 'key_color', None, 'rim_power', 'rim_color', None, 'sweep_cycles', None,
             'exposure', 'view')


class GS_PT_render(_Sub, bpy.types.Panel):
    bl_label = 'Render'
    bl_idname = 'GS_PT_render'
    bl_options = set()
    names = ('fmt', 'fps', 'quality', None, 'engine', 'profile', None, 'output', 'dither')

    def draw(self, context):
        _Sub.draw(self, context)
        l = self.layout
        sc = context.scene
        p = sc.gradient_studio
        prof = p.profile if p.profile != 'AUTO' else detect_profile()
        l.label(text='%s  |  %d x %d  |  %d frames' % (prof, sc.render.resolution_x * sc.render.resolution_percentage // 100,
                                                    sc.render.resolution_y * sc.render.resolution_percentage // 100, sc.frame_end))
        row = l.row(align=True)
        row.operator('gs.render', text='Still', icon='RENDER_STILL').animation = False
        row.operator('gs.render', text='Animation', icon='RENDER_ANIMATION').animation = True
        l.operator('gs.cycles_check', icon='SHADING_RENDERED')
        if platform.system() == 'Darwin' and p.engine == 'EEVEE':
            l.label(text='EEVEE may stall on this Mac: use Cycles', icon='ERROR')


CLASSES = (GS_Props, GS_OT_build, GS_OT_apply_look, GS_OT_seed, GS_OT_preview, GS_OT_cycles_check, GS_OT_render,
           GS_PT_main, GS_PT_gradient, GS_PT_colours, GS_PT_dynamics, GS_PT_accents, GS_PT_surface, GS_PT_glass,
           GS_PT_glass_morph, GS_PT_light, GS_PT_render)


@persistent
def _gs_on_load(*args):
    for sc in bpy.data.scenes:
        if hasattr(sc, 'gradient_studio') and bpy.data.objects.get(OBJ_GRAD):
            try:
                apply_profile(sc)
            except Exception as e:
                print('Gradient Studio: profile on load', e)


def _gs_deferred():
    _gs_on_load()
    return None


def unregister():
    for hl in (bpy.app.handlers.load_post,):
        for h in list(hl):
            if getattr(h, '__name__', '') == '_gs_on_load':
                hl.remove(h)
    for c in reversed(CLASSES):
        old = getattr(bpy.types, c.__name__, None)
        if old is not None:
            try:
                bpy.utils.unregister_class(old)
            except Exception:
                pass


def register():
    unregister()
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.gradient_studio = PointerProperty(type=GS_Props)
    bpy.app.handlers.load_post.append(_gs_on_load)
    try:
        bpy.app.timers.register(_gs_deferred, first_interval=1.0)
    except Exception:
        pass


register()
