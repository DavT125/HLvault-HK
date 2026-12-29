"""
Extensible Designer Heel Alias, Cantonese Slang, Short-Form & Typo Dictionary.
Powers both query expansion in scraper.py and dual-signal (name + visual) scoring in vision_tagger.py.
"""

BRAND_ALIAS_DB = {
    "Christian Louboutin": {
        "short_forms": ["CL", "Loubi", "CLs"],
        "chinese_slang": ["紅底鞋", "紅底", "路鉑廷", "蘿蔔丁"],
        "common_typos": ["Loubutin", "Loubouten", "Louboutine", "Christian Loubutin", "Chirstian Louboutin"],
        "visual_cues": ["紅底", "red sole", "lacquered red"],
        "check_point": "檢查鞋底 Made in Italy 刻印、紅漆光澤度及鞋內燙金字體。"
    },
    "Roger Vivier": {
        "short_forms": ["RV", "RVs"],
        "chinese_slang": ["方扣鞋", "方扣", "鑽扣方頭", "維威耶"],
        "common_typos": ["Rofer Vivier", "Roger Vivien", "Roger Viver", "Rogar Vivier", "Rodger Vivier"],
        "visual_cues": ["方扣", "鑽扣", "square buckle", "crystal buckle"],
        "check_point": "檢查方形鑽扣對稱度、金屬底托厚度及鞋內車線。"
    },
    "Jimmy Choo": {
        "short_forms": ["JC", "JCs"],
        "chinese_slang": ["周仰傑", "閃粉婚鞋", "水晶婚鞋"],
        "common_typos": ["Jimy Choo", "Jimmy Cho", "Jimmie Choo", "JimmyChoo"],
        "visual_cues": ["閃粉", "glitter", "crystal strap", "romy"],
        "check_point": "留意閃粉是否均勻唔脫落及內裏品牌真皮壓印。"
    },
    "Valentino": {
        "short_forms": ["Val", "V家"],
        "chinese_slang": ["華倫天奴", "窩釘鞋", "鉚釘鞋", "窩釘"],
        "common_typos": ["Valentno", "Valintino", "Valantino", "Valentinoo"],
        "visual_cues": ["窩釘", "rockstud", "pyramid stud", "金字塔釘"],
        "check_point": "真品金字塔窩釘反光銳利、邊角分明，搭帶孔位工整。"
    },
    "Sergio Rossi": {
        "short_forms": ["SR", "sr1", "RS"],
        "chinese_slang": ["塞喬羅西", "金屬片尖頭"],
        "common_typos": ["Serigo Rossi", "Sergio Rosi", "Serio Rossi", "SergioRossi"],
        "visual_cues": ["金屬片", "sr1", "metal plate"],
        "check_point": "留意鞋頭金屬片刻字及意大利小羊皮柔軟度（部分賣家會誤寫 SR 為 RS）。"
    },
    "Rene Caovilla": {
        "short_forms": ["RC", "RCs"],
        "chinese_slang": ["蛇鞋", "蛇形鞋", "蛇形閃鑽", "繞踝閃鑽"],
        "common_typos": ["Rene Cavilla", "Renee Caovilla", "Rene Caovila", "René Caovilla"],
        "visual_cues": ["蛇形", "繞踝", "閃鑽繞", "spiral crystal", "cleo"],
        "check_point": "重點問賣家鞋底是否帶銀閃粉（RC標誌），以及有冇甩細鑽。"
    },
    "Salvatore Ferragamo": {
        "short_forms": ["SF", "Ferragamo"],
        "chinese_slang": ["菲拉格慕", "蝴蝶結鞋", "經典蝴蝶結", "Vara", "Varina"],
        "common_typos": ["Vinaigamo", "Vela Camo", "Feragamo", "Ferragmo", "Salvadore Ferragamo", "Feragammo"],
        "visual_cues": ["蝴蝶結", "bow", "gancini", "羅緞蝴蝶結"],
        "check_point": "檢查金屬扣字樣刻印清晰度及羅緞蝴蝶結車線。"
    },
    "Miu Miu": {
        "short_forms": ["MM", "Miumiu"],
        "chinese_slang": ["繆繆", "瑪麗珍"],
        "common_typos": ["MiuMiu", "Mui Mui", "Miu Mu"],
        "visual_cues": ["瑪麗珍", "mary jane", "雙帶", "double strap"],
        "check_point": "檢查鞋墊字體清晰度及搭帶背面縫線針距。"
    },
    "Manolo Blahnik": {
        "short_forms": ["MB", "Manolo"],
        "chinese_slang": ["寶藍鑽扣", "麥諾羅", "婚鞋鑽扣"],
        "common_typos": ["Manollo Blahnik", "Manolo Blanik", "Manolo Blahnic"],
        "visual_cues": ["寶藍", "緞面鑽扣", "hangisi", "royal blue satin"],
        "check_point": "真品水晶扣金屬底座厚實，緞面色澤均勻不偏紫。"
    },
    "Gianvito Rossi": {
        "short_forms": ["GR"],
        "chinese_slang": ["簡維托羅西"],
        "common_typos": ["Gianvitto Rossi", "Gianvito Rosi", "Gianvitto"],
        "visual_cues": ["麂皮尖頭", "suede pump", "pvc plexi"],
        "check_point": "檢查內墊品牌燙金字體及麂皮色澤磨損情況。"
    },
    "Chanel": {
        "short_forms": ["CC", "小香"],
        "chinese_slang": ["香奈兒", "雙色鞋", "拼頭露跟"],
        "common_typos": ["Chanell", "Channl", "Chenel"],
        "visual_cues": ["雙色", "拼頭", "two-tone", "cap toe"],
        "check_point": "低價盤仿品較多，務必索取雙C壓印及鞋內序號相！"
    },
    "Dior": {
        "short_forms": ["CD", "J'Adior"],
        "chinese_slang": ["迪奧", "緞帶貓踭", "刺繡網紗"],
        "common_typos": ["Diro", "Christian Diro", "Jadior"],
        "visual_cues": ["刺繡網紗", "羅緞帶", "ribbon slingback", "comma heel"],
        "check_point": "留意刺繡網紗邊緣有冇起毛及羅緞帶字母織紋。"
    },
    "Saint Laurent": {
        "short_forms": ["YSL", "SLP"],
        "chinese_slang": ["聖羅蘭", "字母跟"],
        "common_typos": ["Saint Laurant", "Yves Saint Laurant", "San Laurent"],
        "visual_cues": ["金色鞋跟", "opyum", "金屬雕塑跟"],
        "check_point": "問清楚金屬跟有冇花痕及鞋底刻印是否端正。"
    },
    "Prada": {
        "short_forms": ["P家"],
        "chinese_slang": ["普拉達", "三角標"],
        "common_typos": ["Parada", "Pradda"],
        "visual_cues": ["三角標", "triangle logo", "brushed leather"],
        "check_point": "檢查三角搪瓷牌字體及鞋內壓印。"
    },
    "Gucci": {
        "short_forms": ["G家", "GG"],
        "chinese_slang": ["古馳", "馬銜扣"],
        "common_typos": ["Guchi", "Guccy", "Guci"],
        "visual_cues": ["馬銜扣", "horsebit", "marmont"],
        "check_point": "檢查金屬馬銜扣重量感及序列號。"
    },
    "Bottega Veneta": {
        "short_forms": ["BV"],
        "chinese_slang": ["編織鞋", "寶緹嘉"],
        "common_typos": ["Botega Veneta", "Bottega Venetta"],
        "visual_cues": ["編織", "intrecciato", "square toe"],
        "check_point": "留意方頭邊緣皮質及內墊壓印。"
    },
    "Aquazzura": {
        "short_forms": ["AQ"],
        "chinese_slang": ["菠蘿鞋", "蝴蝶結綁帶"],
        "common_typos": ["Aquazura", "Aquazurra", "Aquazzurra"],
        "visual_cues": ["菠蘿", "pineapple", "bow tie"],
        "check_point": "檢查鞋底金色小菠蘿標誌及網紗完整性。"
    },
}
