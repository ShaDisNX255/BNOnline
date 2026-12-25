"""Local keyboard and SDL GameController bindings, stored by logical button."""
BUTTONS=(("Up",4),("Down",5),("Left",6),("Right",7),("A",8),("B",0),("L",10),("R",11),("Start",3),("Select",2))
KEY_OPTIONS={"Unbound":None}
KEY_OPTIONS.update({chr(65+i):4+i for i in range(26)})
KEY_OPTIONS.update({str(i):29+i for i in range(1,10)})
KEY_OPTIONS.update({"0":39,"Enter":40,"Backspace":42,"Tab":43,"Space":44,
                    "-":45,"=":46,"[":47,"]":48,"Backslash":49,";":51,"'":52,
                    ",":54,".":55,"/":56,"Caps Lock":57,
                    "Insert":73,"Home":74,"Page Up":75,"Delete":76,"End":77,"Page Down":78,
                    "Right":79,"Left":80,"Down":81,"Up":82,
                    "Numpad /":84,"Numpad *":85,"Numpad -":86,"Numpad +":87,"Numpad Enter":88,
                    **{f"Numpad {i}":88+i for i in range(1,10)},"Numpad 0":98,"Numpad .":99,
                    "Left Ctrl":224,"Left Shift":225,"Right Ctrl":228,"Right Shift":229})
PAD_OPTIONS={"Unbound":None,"A / Cross":0,"B / Circle":1,"X / Square":2,"Y / Triangle":3,
             "Back / Share":4,"Start / Options":6,"Left stick click":7,"Right stick click":8,
             "Left shoulder":9,"Right shoulder":10,"D-pad Up":11,"D-pad Down":12,
             "D-pad Left":13,"D-pad Right":14,"Left stick Up":100,"Left stick Down":101,
             "Left stick Left":102,"Left stick Right":103,"Left trigger":104,"Right trigger":105}
DEFAULT_KEYS=dict(zip((n for n,_ in BUTTONS),("Up","Down","Left","Right","X","Z","A","S","Enter","Backspace")))
DEFAULT_PAD=dict(zip((n for n,_ in BUTTONS),("D-pad Up","D-pad Down","D-pad Left","D-pad Right",
                                         "A / Cross","B / Circle","Left shoulder","Right shoulder",
                                         "Start / Options","Back / Share")))
DEFAULTS={"keyboard":DEFAULT_KEYS,"controller":DEFAULT_PAD}
OPTIONS={"keyboard":KEY_OPTIONS,"controller":PAD_OPTIONS}

def key_label(keysym):
    # Tk's keysyms are translated into the existing SDL scancode labels.
    special={
        "Return":"Enter","BackSpace":"Backspace","space":"Space",
        "minus":"-","underscore":"-","equal":"=","plus":"=",
        "bracketleft":"[","braceleft":"[","bracketright":"]","braceright":"]",
        "backslash":"Backslash","bar":"Backslash","semicolon":";","colon":";",
        "apostrophe":"'","quotedbl":"'","comma":",","less":",",
        "period":".","greater":".","slash":"/","question":"/",
        "Caps_Lock":"Caps Lock","Prior":"Page Up","Next":"Page Down",
        "Control_L":"Left Ctrl","Control_R":"Right Ctrl",
        "Shift_L":"Left Shift","Shift_R":"Right Shift",
        "KP_Divide":"Numpad /","KP_Multiply":"Numpad *","KP_Subtract":"Numpad -",
        "KP_Add":"Numpad +","KP_Enter":"Numpad Enter","KP_Decimal":"Numpad .",
        "KP_Delete":"Numpad .","KP_Insert":"Numpad 0","KP_End":"Numpad 1",
        "KP_Down":"Numpad 2","KP_Next":"Numpad 3","KP_Left":"Numpad 4",
        "KP_Begin":"Numpad 5","KP_Right":"Numpad 6","KP_Home":"Numpad 7",
        "KP_Up":"Numpad 8","KP_Prior":"Numpad 9",
        **{f"KP_{i}":f"Numpad {i}" for i in range(10)},
        **dict(zip(("exclam","at","numbersign","dollar","percent","asciicircum",
                    "ampersand","asterisk","parenleft","parenright"),"1234567890"))
    }
    label=special.get(keysym,keysym.upper() if len(keysym)==1 else keysym)
    return label if label in KEY_OPTIONS and label!="Unbound" else None

def validate(bindings):
    if not isinstance(bindings,dict) or set(bindings)!=set(OPTIONS):
        raise ValueError("Invalid control configuration.")
    for device,opts in OPTIONS.items():
        values=bindings[device]
        if not isinstance(values,dict) or set(values)!=set(DEFAULTS[device]):
            raise ValueError("Every GBA button needs a binding or Unbound.")
        used=set()
        for label in values.values():
            if not isinstance(label,str) or label not in opts:
                raise ValueError(f"Unknown {device} binding.")
            if label!="Unbound" and label in used:
                raise ValueError(f"{device.title()} binding {label} is assigned twice.")
            used.add(label)
    return {device:dict(bindings[device]) for device in OPTIONS}

def defaults():
    return validate(DEFAULTS)

def mapping(bindings,device):
    return {number: OPTIONS[device][bindings[device][name]] for name,number in BUTTONS
            if OPTIONS[device][bindings[device][name]] is not None}

def pressed_buttons(keys,pad,bindings):
    return {button for button,code in mapping(bindings,"keyboard").items() if code in keys} | {
        button for button,code in mapping(bindings,"controller").items() if code in pad}

def tango_bindings(bindings):
    """Physical key names and SDL pad IDs for the isolated Tango process."""
    bindings=validate(bindings)
    special={
        "Enter":"Enter","Backspace":"Backspace","Tab":"Tab","Space":"Space",
        "-":"Minus","=":"Equal","[":"BracketLeft","]":"BracketRight",
        "Backslash":"Backslash",";":"Semicolon","'":"Quote",",":"Comma",
        ".":"Period","/":"Slash","Caps Lock":"CapsLock","Insert":"Insert",
        "Home":"Home","Page Up":"PageUp","Delete":"Delete","End":"End",
        "Page Down":"PageDown","Left Ctrl":"ControlLeft","Right Ctrl":"ControlRight",
        "Left Shift":"ShiftLeft","Right Shift":"ShiftRight",
        "Numpad /":"NumpadDivide","Numpad *":"NumpadMultiply",
        "Numpad -":"NumpadSubtract","Numpad +":"NumpadAdd",
        "Numpad Enter":"NumpadEnter","Numpad .":"NumpadDecimal","Unbound":None,
        **{chr(65+i):"Key"+chr(65+i) for i in range(26)},
        **{str(i):"Digit"+str(i) for i in range(10)},
        **{f"Numpad {i}":f"Numpad{i}" for i in range(10)},
        **{direction:"Arrow"+direction for direction in ("Up","Down","Left","Right")}
    }
    return {name.lower():[special[bindings["keyboard"][name]],
                          PAD_OPTIONS[bindings["controller"][name]]]
            for name,_ in BUTTONS}
