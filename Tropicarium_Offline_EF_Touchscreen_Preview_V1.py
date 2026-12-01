#!/usr/bin/env python3
"""Offline E/F touchscreen input and layout preview. No kiosk application imports.

Uses Tkinter and only reads the literal PANEL_TYPE_CONFIGS dictionary.
No ESP32, backend, POS, fiscal, network, or filesystem writes.
"""
from pathlib import Path
import ast, argparse, tkinter as tk
from tkinter import font as tkfont

APP=Path("/home/wa_stopshop_mb/WA/Main_program/Fis/Panel.py")

def read_layouts():
    source=APP.read_text(encoding="utf-8")
    assignments=[
        node for node in ast.parse(source).body
        if isinstance(node,ast.Assign)
        and len(node.targets)==1
        and isinstance(node.targets[0],ast.Name)
        and node.targets[0].id=="PANEL_TYPE_CONFIGS"]
    if len(assignments)!=1: raise RuntimeError("Cannot find exactly one static panel layout dictionary")
    table=ast.literal_eval(assignments[0].value)
    for name,l,r in [("F",5,5),("E",5,4)]:
        row=table.get(name,{})
        if row.get("left_count")!=l or row.get("right_count")!=r or row.get("visible_items")!=l+r:
            raise RuntimeError(name+" layout does not match expected F/E geometry")
    return table

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--windowed",action="store_true",help="Run in a normal window (default is fullscreen)")
    args=parser.parse_args()
    layouts=read_layouts()
    root=tk.Tk()
    root.title("Tropicarium E/F Touchscreen Preview — NO HARDWARE")
    root.configure(bg="#10151B")
    if not args.windowed: root.attributes("-fullscreen",True)
    basefont=tkfont.Font(family="DejaVu Sans",size=13)
    header=tkfont.Font(family="DejaVu Sans",size=23,weight="bold")
    smaller=tkfont.Font(family="DejaVu Sans",size=11)
    top=tk.Frame(root,bg="#10151B");top.pack(fill="x",padx=18,pady=12)
    tk.Label(top,text="Tropicarium · E/F layout preview",font=header,fg="#ffffff",bg="#10151B").pack(side="left")
    tk.Button(top,text="EXIT",command=root.destroy,font=basefont,width=8,bg="#774A88",fg="white").pack(side="right",padx=4)
    tk.Button(top,text="F / MAIN",command=lambda:render("F"),font=basefont,bg="#404D58",fg="white").pack(side="right",padx=4)
    tk.Button(top,text="E / SIDE",command=lambda:render("E"),font=basefont,bg="#404D58",fg="white").pack(side="right",padx=4)
    tk.Label(root,text="OFFLINE TOUCH TEST — buttons never open doors, send commands, sell items or contact services",
             font=smaller,bg="#10151B",fg="#FFCC88").pack(fill="x",padx=14)
    holder=tk.Frame(root,bg="#10151B");holder.pack(fill="both",expand=True,padx=22,pady=12)
    status=tk.StringVar(value="Select an item; only this label changes.")
    tk.Label(root,textvariable=status,font=basefont,fg="#FFFFFF",bg="#24303A",height=2).pack(fill="x",padx=15,pady=(0,12))
    def select(module,item):
        status.set(f"PREVIEW ONLY — Type {module} · logical item {item} tapped. No hardware/network action.")
    def render(module):
        for widget in holder.winfo_children(): widget.destroy()
        rows=layouts[module]
        left=rows["left_count"]
        right=rows["right_count"]
        cols=(("LEFT",range(1,left+1)),("RIGHT",range(left+1,left+right+1)))
        status.set(f"Type {module}: {left} left + {right} right = {left+right} logical items.")
        for side,ids in cols:
            column=tk.Frame(holder,bg="#1A242C",highlightbackground="#9F7BC0",highlightthickness=2)
            column.pack(side="left",expand=True,fill="both",padx=7)
            tk.Label(column,text=f"{side} · {len(ids)} ITEMS",font=basefont,fg="white",bg="#1A242C").pack(fill="x",pady=8)
            for item in ids:
                tk.Button(column,text=f"ITEM {item}",font=header,bg="#293C4A",fg="white",
                          activebackground="#8863A0",activeforeground="white",
                          command=lambda i=item,m=module:select(m,i)).pack(fill="both",expand=True,padx=12,pady=6)
    root.bind("<Escape>",lambda event:root.destroy())
    render("F")
    root.mainloop()

if __name__=="__main__":
    main()
