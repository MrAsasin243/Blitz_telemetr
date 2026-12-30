"""Значки баз и точек в Blender, видимые сквозь объекты.
Импортируйте *_encounter.glb или *_supremacy.glb, откройте этот файл во вкладке Scripting и нажмите Run."""
import math
import bpy

for obj in list(bpy.data.objects):
    label = obj.get('indicator')
    if not label:
        continue
    text = bpy.data.curves.new('icon_' + label, 'FONT')
    text.body = '\u2691' if label == 'base' else '[%s]' % label
    text.size = 7
    text.align_x = 'CENTER'
    mark = bpy.data.objects.new('icon_' + label, text)
    mark.location = obj.matrix_world.translation
    mark.rotation_euler = (math.pi / 2, 0, 0)
    mark.show_in_front = True
    bpy.context.scene.collection.objects.link(mark)
