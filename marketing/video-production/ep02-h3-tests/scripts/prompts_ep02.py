"""Build every Episode 2 test prompt into prompts/ep02-prompts.json.

Reference order is fixed for all scenes so Subject lines stay word-for-word:
ref_image_0 = <Picture 1> Ep1 reception (both leads, interior look)
ref_image_1 = <Picture 2> Ep1 therapist plain back
ref_image_2 = <Picture 3> Ep1 street (GG-01 rear view, handbag, exterior look)
ref_video_0 = <Video 1> Blender layout (A, B, C); D has no reference video.
Continuation: <Video 1> = last 56 frames of the native T03 take, <Video 2> = Blender layout 340-531.

Prompt A reproduces the earlier prose recipe (chase `conversion` prompt style,
with its exclusion list). B is H3's six-section Ref2VA format with no ban list.
C reuses B verbatim. D is B without <Video 1>; motion is stated in prose and
structure comes from the Fun ControlNet depth pass.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

LOOK = ("<Subject 1> is the original 2004 PlayStation 2 game look shared by <Picture 1>, <Picture 2> and <Picture 3>: "
        "angular low-poly character meshes with simple joint deformation, flat painted textures with visible texel detail, "
        "simple diffuse shading, warm hazy light and a short draw distance.")
GG = ("<Subject 2> is the Goji girl from <Picture 1> and <Picture 3>: an adult woman with a long black ponytail, a maroon "
      "sleeveless athletic top, matching maroon fitted leggings and white trainers, built as an angular PS2 character mesh with painted skin.")
BAG = ("<Subject 3> is her single structured black handbag with a short top handle and a small gold clasp, as carried in <Picture 3>.")
GP = ("<Subject 4> is the Goji physiotherapist from <Picture 1> and <Picture 2>: an adult woman with a short chin-length black bob "
      "tucked behind her ears, a fitted black short-sleeve crew-neck top with a small red Goji mark on her left chest and a plain "
      "black back, black full-length leggings and white shoes, built as an angular PS2 character mesh with painted skin.")
RECEPTION = ("<Subject 5> is the Goji reception from <Picture 1>: warm wood-panelled walls, a maroon and cream checkerboard floor, "
             "wooden shelves with small products, and a long dark-red reception table with a white vase of red ginger flowers.")
STREET = ("<Subject 6> is the Singapore HDB walkway from <Picture 3>: a wide warm-grey pavement beside a road with double yellow "
          "lines, a covered walkway on the left, leafy rain trees, cream and red HDB blocks and a pale blue sky.")
TREATMENT = ("<Subject 7> is the Goji treatment room: cream walls, a warm wooden floor, a yellow exercise mat, a dark treatment "
             "plinth, wooden wall bars and a red exercise ball, rendered in the same painted style as <Picture 1>.")
NPC1 = ("<Subject 8> is a male commuter NPC with short black hair, a light-blue short-sleeve shirt, khaki trousers and brown shoes, "
        "built as an angular PS2 character mesh with painted skin.")
NPC2 = ("<Subject 9> is a male passer-by NPC with a yellow cap, a yellow polo shirt, grey trousers and black shoes, built as an "
        "angular PS2 character mesh with painted skin.")
VIDEO = ("<Video 1> is the Blender layout clip that defines every character's position, body movement, hand and foot contacts, "
         "timing and the camera; its plain untextured placeholder figures and surfaces carry no appearance.")
STYLE = ("The target video is original 2004 PlayStation 2 open-world gameplay footage with angular low-poly characters, flat painted "
         "textures, simple diffuse shading and warm hazy light, framed as vertical 9:16. Every person shares the same painted PS2 "
         "character style.")

RET = {
    'LOOK': "<Subject 1> (appears in [Shot 1]): fully_preserved - every surface and every person is rendered in the painted PS2 style.",
    'GG': "<Subject 2> (appears in [Shot 1]): fully_preserved - ponytail, maroon top, maroon leggings and white trainers stay unchanged.",
    'BAG': "<Subject 3> (appears in [Shot 1]): fully_preserved - one black handbag with a gold clasp, the same size and shape throughout.",
    'GP': "<Subject 4> (appears in [Shot 1]): fully_preserved - short bob, black top with the small chest mark, plain back and black leggings stay unchanged.",
    'RECEPTION': "<Subject 5> (appears in [Shot 1]): fully_preserved - walls, checkerboard floor, shelves, table and vase stay fixed in place.",
    'STREET': "<Subject 6> (appears in [Shot 1]): fully_preserved - pavement, road, covered walkway, trees and blocks stay fixed in place.",
    'TREATMENT': "<Subject 7> (appears in [Shot 1]): fully_preserved - mat, plinth, wall bars, ball and walls stay fixed in place.",
    'NPC1': "<Subject 8> (appears in [Shot 1]): fully_preserved - light-blue shirt and khaki trousers stay unchanged.",
    'NPC2': "<Subject 9> (appears in [Shot 1]): fully_preserved - yellow cap, yellow polo and grey trousers stay unchanged.",
    'VIDEO': "<Video 1> (positions, body movement, contacts, timing and camera): attribute_transfer - motion, contacts and camera are transferred to the styled characters while its placeholder figures and surfaces are fully replaced by <Subject 1>.",
}
SUBJ = {'LOOK': LOOK, 'GG': GG, 'BAG': BAG, 'GP': GP, 'RECEPTION': RECEPTION, 'STREET': STREET, 'TREATMENT': TREATMENT,
        'NPC1': NPC1, 'NPC2': NPC2}

SCENES = {
    't02': dict(
        subjects=['LOOK', 'GG', 'BAG', 'GP', 'RECEPTION'],
        summary=("One continuous eight-second shot in the look of <Subject 1> inside <Subject 5>. <Subject 2> walks up to the "
                 "reception table carrying <Subject 3>, sets the handbag down on the tabletop and lets go, while <Subject 4> turns "
                 "from the shelves to face her and gestures toward her with an open hand"),
        shot=("[Shot 1] A fixed camera at standing height looks across the dark-red reception table of <Subject 5> toward the "
              "wood-panelled back wall. <Subject 2>, the woman with the long black ponytail in the maroon sleeveless top and maroon "
              "leggings, starts at the back of the room and walks toward the camera, carrying <Subject 3>, the black handbag with "
              "the gold clasp, by its top handle in her left hand. She stops behind the table with both feet flat on the "
              "checkerboard floor. She leans forward, lifts the handbag over the tabletop with her left hand and lowers it until "
              "its base rests flat on the table near the left end; her fingers open and release the handle, and the handbag stays "
              "exactly where she placed it for the rest of the shot. She straightens up, her left arm returns to her side, and she "
              "turns her head toward the therapist. On the right, <Subject 4>, the woman with the short black bob in the black "
              "short-sleeve top and black leggings, stands beside the wooden shelves with her side to the camera, looking at the "
              "products. After the handbag is set down she takes two small steps and turns to face the camera and the girl, bringing "
              "her front with the small red mark on her left chest into view. She raises her right "
              "hand, palm open and fingers together, and extends it toward the girl and the handbag in a welcoming gesture, nods "
              "once, and holds the gesture. Both women keep their hands, fingers and feet clearly visible, and each keeps her own "
              "face, hair and clothes. The white vase of red ginger flowers and the small brochure stand stay fixed on the table. "
              "The camera stays still, level and at the same framing throughout. Footsteps tap on the floor and the handbag lands "
              "with a soft thud. These two women are the only people in the room, and every surface keeps the painted PS2 look of "
              "<Subject 1>."),
        motion_d=("Their positions, steps, the hand contact on the handbag and the turn follow the supplied structure exactly."),
        sound=("Soft footsteps on a tiled floor, the light thud of a handbag set on a wooden table, and a quiet air-conditioned room "
               "tone throughout."),
        prose=("Use <Video 1> as the exact motion, layout and camera reference. Use <Picture 1>, <Picture 2> and <Picture 3> as the "
               "appearance references for the whole shot. A continuous eight-second gameplay cutscene in original 2004 GTA San "
               "Andreas PlayStation 2 graphics inside the Goji physiotherapy reception from <Picture 1>, with wood-panelled walls, "
               "a maroon and cream checkerboard floor and a long dark-red table. The Goji girl, an adult woman with a long black "
               "ponytail, maroon sleeveless top, maroon leggings and white trainers, walks toward the camera carrying one black "
               "handbag with a gold clasp in her left hand, stops behind the table, leans forward and sets the handbag down on the "
               "tabletop, lets go and straightens up. The physiotherapist with a short black bob, black short-sleeve top with a "
               "small Goji mark on the left chest, plain back and black leggings stands by the shelves, then turns toward the girl "
               "and gestures with an open hand. Follow the timing, positions and contacts in <Video 1>. Replace the simplified "
               "mockup surfaces with the painted PS2 textures and warm interior light of <Picture 1>. Keep the camera fixed. "
               "No realistic humans, no extra people, no second handbag, no handbag floating or teleporting, no extra fingers, "
               "no cut, no camera movement, no text or HUD overlays. Quiet room ambience and footsteps, no speech or music."),
    ),
    't01': dict(
        subjects=['LOOK', 'GG', 'BAG', 'STREET', 'NPC1', 'NPC2'],
        summary=("One continuous eight-second rear-follow walking shot in the look of <Subject 1> on <Subject 6>. <Subject 2>, "
                 "carrying <Subject 3>, walks away from the camera past <Subject 8>, is briefly hidden as <Subject 9> crosses in "
                 "front of the camera, reappears unchanged and stops on a yellow floor marker"),
        shot=("[Shot 1] A third-person camera follows behind and slightly above <Subject 2>, the woman with the long black ponytail, "
              "maroon sleeveless top, maroon leggings and white trainers, as she walks straight along the warm-grey pavement of "
              "<Subject 6>, away from the camera, at an easy steady pace. She carries <Subject 3>, the black handbag with the gold "
              "clasp, by its top handle in her left hand, and it swings slightly with each step. The covered walkway with grey "
              "pillars runs along the left, the road with double yellow lines runs along the right, and rain trees and HDB blocks "
              "line the distance. <Subject 8>, the commuter in the light-blue shirt and khaki trousers, walks toward the camera on "
              "the right side of the pavement, passes the girl on her right and leaves the frame past the camera on the right. "
              "Next, <Subject 9>, the passer-by in the yellow cap and yellow polo, steps out from under the covered walkway on the "
              "left and crosses the pavement from left to right between the camera and the girl, hiding her for a moment. He "
              "reaches the kerb on the right and stands there facing down the road. The girl reappears with the same ponytail, "
              "maroon outfit, white trainers and the same black handbag in her left hand, keeps walking, slows and stops with both "
              "feet on the round yellow marker painted on the pavement, and stands still. The camera keeps the same distance, "
              "height and heading behind her throughout, moving forward with her and coming to rest as she stops, with the horizon "
              "level. Each person's feet stay on the pavement and each casts a soft shadow from the high afternoon sun. These three "
              "people are the only people in view, and every surface keeps the painted PS2 look of <Subject 1>."),
        motion_d=("Their positions, steps, the crossing and the camera follow the supplied structure exactly."),
        sound=("Trainers scuffing on concrete, distant traffic passing on the road and faint tropical birdsong in the trees."),
        prose=("Use <Video 1> as the exact motion, layout and camera reference. Use <Picture 1>, <Picture 2> and <Picture 3> as the "
               "appearance references for the whole shot. A continuous eight-second rear-follow gameplay shot in original 2004 GTA "
               "San Andreas PlayStation 2 graphics on the Singapore HDB walkway of <Picture 3>. The Goji girl, an adult woman with "
               "a long black ponytail, maroon sleeveless top, maroon leggings and white trainers, walks away from the camera "
               "carrying one black handbag with a gold clasp in her left hand. A commuter in a light-blue shirt and khaki trousers "
               "walks past her toward the camera. A passer-by in a yellow cap and yellow polo crosses in front of the camera and "
               "briefly hides her; she reappears unchanged and stops on a yellow floor marker. Follow the timing, trajectories and "
               "camera in <Video 1>. Replace the simplified mockup surfaces with the painted PS2 textures and warm daylight of "
               "<Picture 3>. Keep the camera behind her at constant distance. No realistic humans, no extra people, no outfit "
               "change, no second handbag, no cut, no orbit, no text or HUD overlays. Street ambience and footsteps, no speech or music."),
    ),
    't03': dict(
        subjects=['LOOK', 'GG', 'GP', 'TREATMENT'],
        summary=("One continuous fifteen-second shot in the look of <Subject 1> inside <Subject 7>. <Subject 2> performs slow "
                 "bodyweight squats on the yellow mat while <Subject 4> watches beside her, nods, claps twice and keeps watching, "
                 "as the camera arcs slowly around them"),
        shot=("[Shot 1] <Subject 2>, the woman with the long black ponytail in the maroon sleeveless top, maroon leggings and white "
              "trainers, stands on the yellow exercise mat in the middle of <Subject 7>, facing the camera with her feet "
              "shoulder-width apart. Beside her on the right stands <Subject 4>, the woman with the short black bob in the black "
              "short-sleeve top with the small red mark on her left chest and black leggings, turned toward the girl. After a "
              "moment the girl begins slow, controlled bodyweight squats: she pushes her hips back, bends her knees over her toes "
              "and lowers until her thighs are almost level, raising both arms straight out in front of her, then rises back to "
              "standing as her arms lower. She repeats the same squat at the same steady rhythm, one every two and a half seconds, "
              "with both heels staying flat on the mat. The therapist watches closely, nods twice, then claps her hands together "
              "twice in encouragement and lowers her hands to her sides. Both women keep their hands, fingers and feet clearly "
              "visible, and each keeps her own face, hair and clothes. The camera starts at the front-left of the women and arcs "
              "slowly to the right around them with small amplitude at slow speed, keeping both full bodies in frame and the "
              "horizon level. The treatment plinth, wall bars and red exercise ball stay in place behind them. These two women are "
              "the only people in the room, and every surface keeps the painted PS2 look of <Subject 1>."),
        motion_d=("Their poses, the squat rhythm and the camera arc follow the supplied structure exactly."),
        sound=("Soft breathing with each squat, the gentle squeak of trainers on a rubber mat, two light hand claps and a quiet "
               "room tone."),
        prose=("Use <Video 1> as the exact motion, layout and camera reference. Use <Picture 1>, <Picture 2> and <Picture 3> as the "
               "appearance references for the whole shot. A continuous fifteen-second gameplay cutscene in original 2004 GTA San "
               "Andreas PlayStation 2 graphics in a Goji physiotherapy treatment room with cream walls, a wooden floor and a yellow "
               "exercise mat. The Goji girl, an adult woman with a long black ponytail, maroon sleeveless top, maroon leggings and "
               "white trainers, does slow bodyweight squats with her arms reaching forward. The physiotherapist with a short black "
               "bob, black short-sleeve top with a small Goji mark on the left chest and black leggings stands beside her, nods "
               "and claps twice. Follow the timing, poses and camera arc in <Video 1>. Replace the simplified mockup surfaces with "
               "the painted PS2 textures and warm interior light of <Picture 1>. No realistic humans, no extra people, no "
               "outfit change, no extra fingers, no cut, no text or HUD overlays. Quiet room tone, breathing and claps, no speech or music."),
    ),
}

CONT_SUMMARY = ("[video continuation] Continue <Video 1> as one unbroken shot in the look of <Subject 1> inside <Subject 7>: "
                "<Subject 2> keeps doing slow bodyweight squats on the yellow mat while <Subject 4> watches, nods twice and claps "
                "twice, following the motion and camera arc of <Video 2>.")
CONT_VIDEO = ("<Video 1> is the end of the previous take, which this video continues directly from its last frame. "
              "<Video 2> is the Blender layout clip that defines every character's position, body movement, hand and foot contacts, "
              "timing and the camera for the continuation; its plain untextured placeholder figures and surfaces carry no appearance.")
CONT_RET = ("<Video 1> (the previous take): fully_preserved - the opening frames continue its last frame exactly, with the same "
            "people, lighting, colours and camera position.\n<Video 2> (positions, body movement, contacts, timing and camera): "
            "attribute_transfer - motion, contacts and camera are transferred to the styled characters while its placeholder figures "
            "and surfaces are fully replaced by <Subject 1>.")
CONT_SHOT = ("[Shot 1] The shot continues from the last frame of <Video 1> without any change in lighting, colour, framing or "
             "camera speed. <Subject 2>, the woman with the long black ponytail in the maroon sleeveless top, maroon leggings and "
             "white trainers, is partway down a squat on the yellow mat; she finishes it and keeps squatting at the same steady "
             "rhythm, hips back, knees over her toes, arms rising straight out in front as she lowers and returning to her sides as "
             "she stands, heels flat on the mat. <Subject 4>, the woman with the short black bob in the black short-sleeve top "
             "with the small red mark on her left chest and black leggings, stands beside her on the right, watching. She nods "
             "twice, then claps her hands together twice in encouragement and lowers her hands to her sides. Both women keep their "
             "hands, fingers and feet clearly visible, and each keeps her own face, hair and clothes. The camera keeps arcing "
             "slowly to the right around them with small amplitude at slow speed, as it was moving at the end of <Video 1>, with "
             "the horizon level. These two women are the only people in the room, and every surface keeps the painted PS2 look of "
             "<Subject 1>.")


def six(scene, video=True, cont=False):
    sc = SCENES[scene]
    subs = '\n'.join(SUBJ[k] for k in sc['subjects'])
    ret = '\n'.join(RET[k] for k in sc['subjects'])
    if cont:
        return '\n\n'.join([f"subject_definitions:\n{subs}\n{CONT_VIDEO}", f"summary:\n{CONT_SUMMARY}",
                            f"retention_analysis:\n{ret}\n{CONT_RET}", f"detailed_description:\n{STYLE}\n{CONT_SHOT}",
                            f"overall_soundscape:\n{sc['sound']}", "non_diegetic_music:\nN/A"])
    vline = f"\n{VIDEO}" if video else ''
    vret = f"\n{RET['VIDEO']}" if video else ''
    summary = sc['summary'] + (', following the motion and camera structure of <Video 1>.' if video else '. ' + sc['motion_d'])
    shot = sc['shot'] if video else sc['shot'] + ' ' + sc['motion_d']
    return '\n\n'.join([f"subject_definitions:\n{subs}{vline}", f"summary:\n[reference generation] {summary}",
                        f"retention_analysis:\n{ret}{vret}", f"detailed_description:\n{STYLE}\n{shot}",
                        f"overall_soundscape:\n{sc['sound']}", "non_diegetic_music:\nN/A"])


out = {}
for s, sc in SCENES.items():
    out[f'{s}/A'] = sc['prose']
    out[f'{s}/B'] = six(s)
    out[f'{s}/C'] = six(s)
    out[f'{s}/D'] = six(s, video=False)
out['t03/CONT'] = six('t03', cont=True)
# L: B with the look Subject anchored to the street reference only (<Picture 3>, the
# bible's stronger PS2 anchor); cast lines unchanged.
LOOK_L = ("<Subject 1> is the original 2004 PlayStation 2 game look of <Picture 3>: angular low-poly character meshes with "
          "simple joint deformation, flat painted textures with visible texel detail, simple diffuse shading, warm hazy light "
          "and a short draw distance; the people of <Picture 1> and <Picture 2> are rebuilt in this look.")
out['t02/L'] = out['t02/B'].replace(LOOK, LOOK_L)
assert out['t02/L'] != out['t02/B']
# ---- Walking-motion test (30 Nov): who decides how the body moves.
SWAGGER = ("She walks with a loose, confident swagger: hips swaying, shoulders counter-rotating against her steps, arms "
           "swinging naturally and alternating natural steps, with the handbag swinging gently from her left hand.")
NPC_GAIT = "Each passer-by walks with a relaxed, natural gait."
# W1: H3 from the Episode 1 street still (first frame + only reference) and the description.
W1 = "\n\n".join([
 "subject_definitions:\n"
 "<Subject 1> is the original 2004 PlayStation 2 game look of <Picture 1>: angular low-poly character meshes with simple joint deformation, flat painted textures with visible texel detail, simple diffuse shading, warm hazy light and a short draw distance.\n"
 "<Subject 2> is the Goji girl in <Picture 1>: an adult woman with a long black ponytail, a maroon sleeveless athletic top, matching maroon fitted leggings and white trainers, built as an angular PS2 character mesh with painted skin.\n"
 "<Subject 3> is her single structured black handbag with a short top handle and a small gold clasp, carried in her left hand in <Picture 1>.\n"
 "<Subject 4> is the Singapore pavement in <Picture 1>: a bus shelter on the left, a road with double yellow lines and an SBS Transit bus on the right, rain trees and cream and red HDB blocks.\n"
 + NPC1.replace('<Subject 8>', '<Subject 5>') + "\n" + NPC2.replace('<Subject 9>', '<Subject 6>'),
 "summary:\n[keyframe completion] One continuous eight-second rear-follow walking shot in the look of <Subject 1> that starts exactly on <Picture 1>. <Subject 2>, carrying <Subject 3>, walks away from the camera along <Subject 4> past <Subject 5>, is briefly hidden as <Subject 6> crosses in front of the camera, reappears unchanged and stops on a yellow floor marker.",
 "retention_analysis:\n<Picture 1> (first frame of [Shot 1]): fully_preserved - the video opens on this exact frame.\n"
 "<Subject 1> (appears in [Shot 1]): fully_preserved - every surface and every person keeps the painted PS2 style of <Picture 1>.\n"
 "<Subject 2> (appears in [Shot 1]): fully_preserved - ponytail, maroon top, maroon leggings and white trainers stay unchanged.\n"
 "<Subject 3> (appears in [Shot 1]): fully_preserved - one black handbag with a gold clasp, always in her left hand.\n"
 "<Subject 4> (appears in [Shot 1]): fully_preserved - shelter, road, bus, trees and blocks stay fixed in place.\n"
 "<Subject 5> (appears in [Shot 1]): fully_preserved - light-blue shirt and khaki trousers stay unchanged.\n"
 "<Subject 6> (appears in [Shot 1]): fully_preserved - yellow cap, yellow polo and grey trousers stay unchanged.",
 "detailed_description:\n" + STYLE + "\n[Shot 1] At 0.00 seconds the video is exactly <Picture 1>. The camera follows behind and slightly above <Subject 2>, the woman with the long black ponytail, maroon sleeveless top, maroon leggings and white trainers, as she walks straight along the pavement of <Subject 4>, away from the camera. " + SWAGGER +
 " The bus shelter passes on the left and the SBS bus drives on ahead down the road on the right. <Subject 5>, the commuter in the light-blue shirt and khaki trousers, walks toward the camera on the right side of the pavement, passes the girl on her right and leaves the frame past the camera. Next, <Subject 6>, the passer-by in the yellow cap and yellow polo, steps out from the bus shelter on the left and crosses the pavement from left to right between the camera and the girl, hiding her for a moment, then stands at the kerb on the right. " + NPC_GAIT +
 " The girl reappears with the same ponytail, maroon outfit, white trainers and the same black handbag in her left hand, keeps walking, slows and stops with both feet on a round yellow marker painted on the pavement, and stands still. The camera keeps the same distance, height and heading behind her, moving forward with her and coming to rest as she stops. These three people and the bus driver are the only people in view, and every surface keeps the painted PS2 look of <Subject 1>.",
 "overall_soundscape:\n" + SCENES['t01']['sound'],
 "non_diegetic_music:\nN/A"])
# W2: T01 six-section prompt with a path-marker guide: the clip gives paths and camera only.
VIDEO_MARK = ("<Video 1> is the Blender layout clip that defines each person's path, position, timing and the camera; every "
              "person in it is a plain grey upright pillar that marks position only; body movement and appearance come from "
              "the description and <Subject 1>.")
RET_MARK = ("<Video 1> (paths, timing and camera): attribute_transfer - paths, spacing and camera are transferred; each "
            "person's body movement comes from the description and their look from <Subject 1>.")
W2 = six('t01').replace(VIDEO, VIDEO_MARK).replace(RET['VIDEO'], RET_MARK)
W2 = W2.replace("at an easy steady pace.", "at an easy steady pace. " + SWAGGER).replace(
    "These three people are the only people in view", NPC_GAIT + " These three people are the only people in view")
assert W2.count(SWAGGER) == 1 and VIDEO_MARK in W2
# W3: the Episode 1 LTX prose recipe (goji-reel-animation-v8 jobs.json, 01-swagger) plus the T01 events.
W3 = ("A continuous shot rendered as original 2004 GTA San Andreas PS2 gameplay: low-polygon characters, angular geometry, "
      "simple diffuse textures and warm baked lighting. Preserve the reference character, maroon yoga outfit, black ponytail, "
      "black purse and environment. The young woman walks forward with a loose confident swagger and alternating natural "
      "steps, her purse swinging gently. The camera follows directly behind at a constant distance. The SBS bus continues "
      "away. Her back remains toward the camera. A commuter in a light-blue shirt and khaki trousers walks toward the camera "
      "on her right and passes her. A passer-by in a yellow cap and yellow polo shirt steps out of the bus shelter and crosses "
      "in front of the camera from left to right, briefly hiding her, then stands at the kerb. She slows and stops on a round "
      "yellow marker painted on the pavement. No music, dialogue, captions or HUD.")

out['t01/W1'] = W1
out['t01/W2'] = W2
out['t01/W3'] = W3
(ROOT / 'prompts').mkdir(exist_ok=True)
(ROOT / 'prompts' / 'ep02-prompts.json').write_text(json.dumps(out, indent=1))
for k, v in out.items():
    if k.endswith('/B') or k.endswith('CONT'):
        dd = v.split('detailed_description:\n')[1].split('\n\noverall')[0]
        print(k, 'detailed words', len(dd.split()))
